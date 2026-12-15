package com.litedata.web;

import com.litedata.data.DatabaseType;
import com.litedata.quality.*;
import com.litedata.service.QueryPage;
import com.litedata.store.PlatformMapper;
import jakarta.servlet.http.HttpServletRequest;

import java.security.Principal;
import java.sql.SQLException;
import java.util.*;
import org.springframework.http.CacheControl;
import org.springframework.http.ResponseEntity;

import org.springframework.stereotype.Controller;
import org.springframework.ui.Model;
import org.springframework.util.StringUtils;
import org.springframework.validation.BindingResult;
import org.springframework.web.bind.WebDataBinder;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.servlet.mvc.support.RedirectAttributes;
import org.springframework.web.util.UriComponentsBuilder;

@Controller
@RequestMapping("/quality")
public class QualityController {
    public record SourceOption(Long id, String name) {
    }

    private static final String FULL_SCAN = "FULL";
    private static final String INCREMENTAL_SCAN = "INCREMENTAL";

    private final QualityService quality;
    private final PlatformMapper platform;
    private final QualityScanner scanner;

    public QualityController(QualityService quality, PlatformMapper platform, QualityScanner scanner) {
        this.quality = quality;
        this.platform = platform;
        this.scanner = scanner;
    }

    @ModelAttribute("activeNav")
    String activeNav() {
        return "quality";
    }

    @ModelAttribute("canEdit")
    boolean canEdit(HttpServletRequest r) {
        return r.isUserInRole("ADMIN") || r.isUserInRole("DEVELOPER");
    }

    @ModelAttribute("canManageUsers")
    boolean canManageUsers(HttpServletRequest r) {
        return r.isUserInRole("ADMIN");
    }

    @InitBinder("draft")
    void bind(WebDataBinder b) {
        b.setAutoGrowCollectionLimit(30);
        b.setAllowedFields("name", "sourceId", "tableName", "owner", "description", "cronExpression", "timeColumn", "windowHours", "timeoutSeconds", "version",
            "rules[*].name", "rules[*].type", "rules[*].columns", "rules[*].parameter1", "rules[*].parameter2", "rules[*].referenceTable", "rules[*].referenceColumn", "rules[*].toleranceCount", "rules[*].tolerancePercent", "rules[*].severity");
    }

    @ExceptionHandler(org.springframework.beans.InvalidPropertyException.class)
    org.springframework.http.ResponseEntity<String> invalidRuleIndex() {
        return org.springframework.http.ResponseEntity.badRequest().body("规则索引无效，每个任务最多30条规则");
    }

    @GetMapping
    String list(@RequestParam(defaultValue = "") String keyword, @RequestParam Map<String, String> params, Model m) {
        keyword = quality.keyword(keyword);
        var page = ListPagination.prepare(m, "/quality", params, quality.count(keyword));
        m.addAttribute("tasks", quality.list(keyword, page));
        m.addAttribute("keyword", keyword);
        return "quality";
    }

    @GetMapping("/alerts")
    String alerts(@RequestParam Map<String, String> params, Model model) {
        var page = ListPagination.prepare(model, "/quality/alerts", params, quality.alertCount());
        model.addAttribute("alerts", quality.alerts(page));
        return "quality-alerts";
    }

    @GetMapping("/new")
    String create(Model m) {
        var t = new QualityTask();
        t.getRules().add(new QualityRule());
        return form(m, t, null, false);
    }

    @GetMapping("/{id}/edit")
    String edit(@PathVariable long id, @RequestParam Map<String, String> params, Model m) {
        var task = quality.require(id);
        editNavigation(m, params);
        return form(m, task, id, StringUtils.hasText(task.getTimeColumn()));
    }

    private void editNavigation(Model model, Map<String, String> params) {
        if (!"list".equals(params.get("returnTo"))) {
            model.addAttribute("returnParams", Map.of("returnTo", "detail"));
            return;
        }
        var page = QueryPage.parse(params, 20);
        String keyword = quality.keyword(params.get("keyword"));
        var path = UriComponentsBuilder.fromPath("/quality")
            .queryParam("pageNum", page.pageNum()).queryParam("pageSize", page.pageSize());
        if (!keyword.isEmpty()) path.queryParam("keyword", "{keyword}");
        model.addAttribute("listReturnPath", path.encode().buildAndExpand(keyword).toUriString());
        model.addAttribute("returnParams", Map.of("returnTo", "list", "pageNum", page.pageNum(),
            "pageSize", page.pageSize(), "keyword", keyword));
    }

    @GetMapping("/schema")
    @ResponseBody
    ResponseEntity<List<String>> schema(@RequestParam(required = false) Long sourceId,
                                        @RequestParam(required = false) String table) {
        try {
            return ResponseEntity.ok().cacheControl(CacheControl.noStore()).body(scanner.schemaNames(sourceId, table));
        } catch (IllegalArgumentException e) {
            return ResponseEntity.badRequest().build();
        } catch (SQLException e) {
            return ResponseEntity.status(503).build();
        }
    }

    @GetMapping("/{id}")
    String detail(@PathVariable long id, @RequestParam Map<String, String> params, Model m) {
        var t = quality.require(id);
        m.addAttribute("task", t);
        m.addAttribute("rules", t.getRules());
        var page = ListPagination.prepare(m, "/quality/" + id, params, quality.runCount(id));
        m.addAttribute("runs", quality.runs(id, page));
        return "quality-detail";
    }

    @GetMapping("/runs/{id}")
    String runDetail(@PathVariable long id, Model m) {
        var r = quality.run(id);
        m.addAttribute("run", r);
        m.addAttribute("task", quality.require(r.getTaskId()));
        m.addAttribute("results", quality.results(id));
        return "quality-run-detail";
    }

    @PostMapping
    String create(@ModelAttribute("draft") QualityTask draft, BindingResult errors,
                  @RequestParam Map<String, String> params, Model m, Principal p, RedirectAttributes r) {
        return save(null, draft, errors, params, m, p, r);
    }

    @PostMapping("/{id}")
    String update(@PathVariable long id, @ModelAttribute("draft") QualityTask draft, BindingResult errors,
                  @RequestParam Map<String, String> params, Model m, Principal p, RedirectAttributes r) {
        editNavigation(m, params);
        return save(id, draft, errors, params, m, p, r);
    }

    private String save(Long id, QualityTask draft, BindingResult errors, Map<String, String> params,
                        Model m, Principal p, RedirectAttributes r) {
        String scanMode = params.get("scanMode");
        boolean incremental = scanMode == null ? StringUtils.hasText(draft.getTimeColumn()) : INCREMENTAL_SCAN.equals(scanMode);
        try {
            if (FULL_SCAN.equals(scanMode)) {
                draft.setTimeColumn("");
            } else if (INCREMENTAL_SCAN.equals(scanMode)) {
                if (!StringUtils.hasText(draft.getTimeColumn()) || !StringUtils.hasText(params.get("windowHours")))
                    throw new IllegalArgumentException("增量扫描必须填写时间字段和窗口小时");
            } else if (scanMode != null) {
                throw new IllegalArgumentException("请选择有效的扫描方式");
            }
            if (errors.hasErrors()) {
                m.addAttribute("ruleError", errors.hasFieldErrors() && errors.getFieldErrors().stream()
                    .allMatch(field -> field.getField().startsWith("rules[")));
                throw new IllegalArgumentException("表单格式有误，请检查规则类型、数值、数据源和字段配置");
            }
            quality.save(id, draft, p.getName());
            r.addFlashAttribute("success", "质量任务已保存；修改配置会暂停原有定时调度，请按需重新启用");
            if (id != null && "detail".equals(params.get("returnTo"))) return "redirect:/quality/" + id;
            return "redirect:" + Objects.toString(m.getAttribute("listReturnPath"), "/quality");
        } catch (QualityValidation.InvalidRuleException e) {
            m.addAttribute("ruleError", true);
            m.addAttribute("error", e.getMessage());
        } catch (IllegalArgumentException e) {
            m.addAttribute("error", e.getMessage());
        } catch (org.springframework.dao.DuplicateKeyException e) {
            m.addAttribute("error", "质量任务名称已存在（含已删除任务），请使用其他名称");
        }
        return form(m, draft, id, incremental);
    }

    @PostMapping("/{id}/run")
    String start(@PathVariable long id, @RequestParam int version, Principal p) {
        return "redirect:/quality/runs/" + quality.start(id, version, p.getName());
    }

    @PostMapping("/{id}/schedule")
    String schedule(@PathVariable long id, @RequestParam int version, Principal p, RedirectAttributes r) {
        quality.schedule(id, version, true, p.getName());
        r.addFlashAttribute("success", "定时扫描已启用，使用北京时间；平台在线时运行");
        return "redirect:/quality/" + id;
    }

    @PostMapping("/{id}/pause")
    String pause(@PathVariable long id, @RequestParam int version, Principal p, RedirectAttributes r) {
        quality.schedule(id, version, false, p.getName());
        r.addFlashAttribute("success", "定时扫描已停用");
        return "redirect:/quality/" + id;
    }

    @PostMapping("/{id}/archive")
    String archive(@PathVariable long id, @RequestParam int version, Principal p, RedirectAttributes r) {
        quality.archive(id, version, p.getName());
        r.addFlashAttribute("success", "任务已删除，历史配置与扫描结果保留");
        return "redirect:/quality";
    }

    private String form(Model m, QualityTask draft, Long id, boolean incremental) {
        m.addAttribute("draft", draft);
        m.addAttribute("taskId", id);
        m.addAttribute("incrementalScan", incremental);
        m.addAttribute("ruleTypes", RuleType.values());
        m.addAttribute("sources", platform.sources().stream()
            .filter(s -> s.getDatabaseType() == DatabaseType.MYSQL)
            .map(s -> new SourceOption(s.getId(), s.getName())).toList());
        return "quality-form";
    }
}
