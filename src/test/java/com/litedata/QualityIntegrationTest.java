package com.litedata;

import static org.assertj.core.api.Assertions.*;
import static org.springframework.security.test.web.servlet.request.SecurityMockMvcRequestPostProcessors.*;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.*;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

import com.litedata.data.SourceService;
import com.litedata.quality.*;
import com.litedata.store.QualityMapper;

import java.math.BigDecimal;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.LocalDateTime;
import java.time.ZoneId;
import java.util.*;

import org.flywaydb.core.Flyway;
import org.junit.jupiter.api.*;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.webmvc.test.autoconfigure.AutoConfigureMockMvc;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.request.MockHttpServletRequestBuilder;
import org.testcontainers.junit.jupiter.*;
import org.testcontainers.mysql.MySQLContainer;

/**
 * Exercises V6 with the same MySQL JDBC protocol used for the Doris-compatible warehouse.
 */
@SpringBootTest
@AutoConfigureMockMvc
@Testcontainers
class QualityIntegrationTest {
    private static final ZoneId TZ = QualityValidation.ZONE;

    @Container
    static final MySQLContainer MYSQL = new MySQLContainer("mysql:8.4")
        .withDatabaseName("platform").withUsername("platform").withPassword("quality-test-password");

    @DynamicPropertySource
    static void properties(DynamicPropertyRegistry r) {
        r.add("spring.datasource.url", MYSQL::getJdbcUrl);
        r.add("spring.datasource.username", MYSQL::getUsername);
        r.add("spring.datasource.password", MYSQL::getPassword);
        r.add("platform.doris.jdbc-url", MYSQL::getJdbcUrl);
        r.add("platform.doris.username", MYSQL::getUsername);
        r.add("platform.doris.password", MYSQL::getPassword);
        r.add("platform.encryption-key", () -> "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=");
        r.add("platform.internal-token", () -> "quality-test-internal-token-0123456789");
        r.add("platform.admin-password", () -> "QualityAdminPassword2026");
        r.add("platform.quality.scheduling-enabled", () -> "false");
        r.add("spring.flyway.clean-disabled", () -> "false");
    }

    @Autowired
    MockMvc mvc;
    @Autowired
    JdbcTemplate jdbc;
    @Autowired
    QualityService service;
    @Autowired
    SourceService sources;
    @Autowired
    QualityMapper mapper;
    @Autowired
    Flyway flyway;

    @BeforeEach
    void clean() {
        flyway.clean();
        flyway.migrate();

        jdbc.execute("CREATE TABLE quality_reference(id BIGINT PRIMARY KEY)");
        jdbc.update("INSERT INTO quality_reference VALUES(1)");
        jdbc.execute("CREATE TABLE quality_fixture(id BIGINT, code VARCHAR(20), amount DECIMAL(12,2), note VARCHAR(30), category VARCHAR(20), ref_id BIGINT, occurred_at DATETIME, ends_at INT)");
        jdbc.update("INSERT INTO quality_fixture VALUES(1,'A',10,'ok','good',1,?,?)", now().minusHours(1), 10);
        jdbc.update("INSERT INTO quality_fixture VALUES(1,'',-2,'too-long-note','bad',99,?,?)", now().plusHours(2), 1);
        jdbc.execute("CREATE TABLE quality_empty(occurred_at DATETIME)");
        jdbc.execute("CREATE TABLE quality_window(occurred_at DATETIME)");
        jdbc.update("INSERT INTO quality_window VALUES(?)", now().minusHours(2));
        jdbc.update("INSERT INTO quality_window VALUES(?)", now().minusMinutes(30));
        jdbc.update("INSERT INTO quality_window VALUES(?)", now().plusHours(2));
    }

    @Test
    void listsQualityTablesAndColumnsForWarehouseAndRegisteredMysql() throws Exception {
        sources.create("质量 MySQL", MYSQL.getJdbcUrl(), MYSQL.getUsername(), MYSQL.getPassword());
        sources.create("非质量数据源", "jdbc:postgresql://localhost:5432/platform", "platform", "");
        String sourceId = jdbc.queryForObject("SELECT id FROM data_source WHERE name = ?", Long.class, "质量 MySQL").toString();
        String pgId = jdbc.queryForObject("SELECT id FROM data_source WHERE name = ?", Long.class, "非质量数据源").toString();
        var developer = user("dev").roles("DEVELOPER");
        for (String id : List.of("", sourceId)) {
            mvc.perform(get("/quality/schema").param("sourceId", id).with(developer))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$", org.hamcrest.Matchers.hasItems("quality_fixture", "quality_reference")));
            mvc.perform(get("/quality/schema").param("sourceId", id).param("table", "quality_fixture").with(developer))
                .andExpect(status().isOk())
                .andExpect(content().json("""
                    ["id","code","amount","note","category","ref_id","occurred_at","ends_at"]
                    """));
        }
        mvc.perform(get("/quality/schema").param("sourceId", pgId).with(developer)).andExpect(status().isBadRequest());
        mvc.perform(get("/quality/schema").param("table", "warehouse.quality_fixture").with(developer)).andExpect(status().isBadRequest());
        mvc.perform(get("/quality/schema").param("table", "missing_quality_table").with(developer)).andExpect(status().isServiceUnavailable())
            .andExpect(content().string(""));
        mvc.perform(get("/quality/schema").with(user("viewer").roles("VIEWER"))).andExpect(status().isForbidden());

        var draft = task("cascade-form", List.of(rule("nonnull", RuleType.NOT_NULL, "id,code", "", "")));
        draft.setSourceId(Long.valueOf(sourceId));
        long id = service.save(null, draft, "dev");
        for (String path : List.of("/quality/new", "/quality/" + id + "/edit")) {
            String html = mvc.perform(get(path).with(developer)).andExpect(status().isOk())
                .andReturn().getResponse().getContentAsString();
            assertThat(html).contains("data-quality-schema-url=\"/quality/schema\"", "任一项超限即触发，任一项为 0 即要求零异常",
                "质量 MySQL", "data-initial-step=\"1\"", "data-step-count=\"2\"").doesNotContain("非质量数据源")
                .containsSubsequence("data-wizard-target=\"1\"", "任务基础信息", "data-wizard-target=\"2\"", "扫描规则",
                    "data-wizard-step=\"1\"", "name=\"name\"", "name=\"tableName\"", "name=\"scanMode\"",
                    "name=\"timeColumn\"", "data-wizard-step=\"2\"", "data-quality-add-rule", "name=\"rules[0].name\"",
                    "name=\"rules[0].columns\"", "data-wizard-back", "data-wizard-next", "保存质量任务");
            if (path.endsWith("/edit")) assertThat(html).contains("value=\"quality_fixture\"", "value=\"id,code\"");
        }
    }

    @Test
    void persistsV6CrudVersionsPagesAndTemplates() throws Exception {
        long id = service.save(null, task("first", List.of(rule("nulls", RuleType.NOT_NULL, "code", "", ""))), "dev");
        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM quality_task", Integer.class)).isEqualTo(1);
        var saved = service.require(id);
        assertThat(saved.getVersion()).isEqualTo(1);
        assertThat(saved.getRules()).hasSize(1);
        saved.setName("renamed");
        saved.setRules(List.of(rule("positive", RuleType.POSITIVE, "amount", "", "")));
        service.save(id, saved, "dev");
        assertThat(service.require(id).getVersion()).isEqualTo(2);
        var stale = service.require(id);
        stale.setVersion(1);
        assertThatIllegalArgumentException().isThrownBy(() -> service.save(id, stale, "dev")).withMessageContaining("变化");
        saved = service.require(id);
        saved.setCronExpression("0 0 * * * *");
        service.save(id, saved, "dev");
        service.schedule(id, 3, true, "dev");
        assertThat(service.require(id)).satisfies(t -> {
            assertThat(t.isEnabled()).isTrue();
            assertThat(t.getNextRunAt()).isNotNull();
        });
        service.schedule(id, 4, false, "dev");
        assertThat(service.require(id).isEnabled()).isFalse();
        service.save(null, task("second", List.of(rule("rows", RuleType.ROW_COUNT, "", "0", "9"))), "dev");
        for (String path : List.of("/quality", "/quality/new", "/quality/" + id, "/quality/" + id + "/edit"))
            mvc.perform(get(path).with(user("dev").roles("DEVELOPER"))).andExpect(status().isOk()).andExpect(content().contentTypeCompatibleWith("text/html"));
        mvc.perform(get("/quality").param("pageSize", "1").with(user("dev").roles("DEVELOPER"))).andExpect(model().attribute("totalCount", 2L)).andExpect(model().attribute("hasMore", true));
        mvc.perform(get("/quality").param("pageNum", "0").with(user("dev").roles("DEVELOPER"))).andExpect(status().isBadRequest());
        mvc.perform(get("/quality").with(user("viewer").roles("VIEWER"))).andExpect(status().isOk()).andExpect(content().string(org.hamcrest.Matchers.not(org.hamcrest.Matchers.containsString("新增质量任务"))));
        mvc.perform(get("/quality/new").with(user("viewer").roles("VIEWER"))).andExpect(status().isForbidden());
        mvc.perform(get("/quality/" + id + "/edit").with(user("viewer").roles("VIEWER"))).andExpect(status().isForbidden());
        mvc.perform(post("/quality").with(user("viewer").roles("VIEWER")).with(csrf())).andExpect(status().isForbidden());
        mvc.perform(post("/quality/" + id + "/run").param("version", "2").with(user("dev").roles("DEVELOPER"))).andExpect(status().isForbidden());
        mvc.perform(post("/quality").with(user("dev").roles("DEVELOPER")).with(csrf()).param("name", "").param("tableName", "quality_fixture").param("owner", "dev"))
            .andExpect(status().isOk()).andExpect(content().string(org.hamcrest.Matchers.containsString("任务名称不能为空")));
    }

    @Test
    void qualityWizardRestoresTheFailedStepAndEditOrigin() throws Exception {
        var developer = user("dev").roles("DEVELOPER");
        var invalidBasics = mvc.perform(scanModeForm("/quality", "FULL").param("cronExpression", "bad-cron"))
            .andExpect(status().isOk()).andReturn().getResponse().getContentAsString();
        assertThat(invalidBasics).contains("data-initial-step=\"1\"", "value=\"bad-cron\"", "value=\"non-null code\"");

        mvc.perform(scanModeForm("/quality", "FULL").param("rules[0].toleranceCount", "bad-number"))
            .andExpect(status().isOk()).andExpect(model().attribute("ruleError", true));

        long id = service.save(null, task("scan mode", List.of(rule("nonnull", RuleType.NOT_NULL, "code", "", ""))), "dev");
        String path = "/quality/" + id;
        String listPath = "/quality?pageNum=2&pageSize=10&keyword=scan%20%26%20mode";
        var edit = mvc.perform(get(path + "/edit").with(developer).param("returnTo", "list")
                .param("pageNum", "2").param("pageSize", "10").param("keyword", "scan & mode"))
            .andExpect(status().isOk()).andExpect(model().attribute("listReturnPath", listPath))
            .andReturn().getResponse().getContentAsString();
        assertThat(edit).contains("href=\"" + listPath.replace("&", "&amp;") + "\">取消", "name=\"returnTo\" value=\"list\"");

        var invalidRule = mvc.perform(scanModeForm(path, "FULL").param("version", "1").param("returnTo", "list")
                .param("pageNum", "2").param("pageSize", "10").param("keyword", "scan & mode")
                .param("rules[1].name", "non-null code").param("rules[1].type", "NOT_NULL").param("rules[1].columns", "amount"))
            .andExpect(status().isOk()).andExpect(model().attribute("listReturnPath", listPath))
            .andReturn().getResponse().getContentAsString();
        assertThat(invalidRule).contains("data-initial-step=\"2\"", "同一任务的规则名称不能重复",
            "value=\"scan mode\"", "name=\"rules[1].columns\"", "value=\"amount\"");
        mvc.perform(scanModeForm(path, "FULL").param("version", "1").param("returnTo", "list")
                .param("pageNum", "2").param("pageSize", "10").param("keyword", "scan & mode"))
            .andExpect(redirectedUrl(listPath));

        mvc.perform(get(path + "/edit").with(developer))
            .andExpect(content().string(org.hamcrest.Matchers.containsString("name=\"returnTo\" value=\"detail\"")));
        mvc.perform(scanModeForm(path, "FULL").param("version", "2").param("returnTo", "detail"))
            .andExpect(redirectedUrl(path));
    }

    @Test
    void selectsAndPersistsScanModeFromQualityForm() throws Exception {
        mvc.perform(get("/quality/new").with(user("dev").roles("DEVELOPER")))
            .andExpect(status().isOk()).andExpect(model().attribute("incrementalScan", false));

        String requiredFields = "增量扫描必须填写时间字段和窗口小时";
        mvc.perform(scanModeForm("/quality", "INCREMENTAL").param("timeColumn", "  ").param("windowHours", "48"))
            .andExpect(status().isOk()).andExpect(model().attribute("incrementalScan", true))
            .andExpect(model().attribute("error", requiredFields));
        mvc.perform(scanModeForm("/quality", "INCREMENTAL").param("timeColumn", "occurred_at"))
            .andExpect(status().isOk()).andExpect(model().attribute("incrementalScan", true))
            .andExpect(model().attribute("error", requiredFields));

        mvc.perform(scanModeForm("/quality", "INCREMENTAL").param("timeColumn", "occurred_at").param("windowHours", "48"))
            .andExpect(redirectedUrl("/quality"));
        long id = jdbc.queryForObject("SELECT id FROM quality_task WHERE name = ?", Long.class, "scan mode");
        var task = service.require(id);
        assertThat(task.getTimeColumn()).isEqualTo("occurred_at");
        assertThat(task.getWindowHours()).isEqualTo(48);

        String editPath = "/quality/" + id + "/edit";
        String editHtml = mvc.perform(get(editPath).with(user("dev").roles("DEVELOPER")))
            .andExpect(status().isOk()).andExpect(model().attribute("incrementalScan", true))
            .andReturn().getResponse().getContentAsString();
        writePreview("edit-form.html", editHtml);

        mvc.perform(scanModeForm("/quality/" + id, "FULL").param("version", Integer.toString(task.getVersion()))
                .param("timeColumn", "occurred_at").param("windowHours", "48"))
            .andExpect(redirectedUrl("/quality"));
        var fullScan = service.require(id);
        assertThat(fullScan.getTimeColumn()).isEmpty();
        assertThat(fullScan.getWindowHours()).isEqualTo(48);
        mvc.perform(get(editPath).with(user("dev").roles("DEVELOPER")))
            .andExpect(status().isOk()).andExpect(model().attribute("incrementalScan", false));
    }

    @Test
    void executesAllMysqlCompatibleRulesAndPreservesSafeErrors() throws Exception {
        List<QualityRule> rules = new ArrayList<>(List.of(
            rule("not-null", RuleType.NOT_NULL, "code", "", ""), rule("not-blank", RuleType.NOT_BLANK, "code", "", ""),
            rule("unique", RuleType.UNIQUE, "id", "", ""), rule("range", RuleType.RANGE, "amount", "0", "100"),
            rule("length", RuleType.LENGTH, "note", "1", "5"), rule("regex", RuleType.REGEX, "code", "^[A-Z]+$", ""),
            rule("enum", RuleType.ENUM, "category", "good\nok", ""), rule("nonnegative", RuleType.NON_NEGATIVE, "amount", "", ""),
            rule("positive", RuleType.POSITIVE, "amount", "", ""), rule("future", RuleType.FUTURE_TIME, "occurred_at", "", ""),
            rule("rows", RuleType.ROW_COUNT, "", "1", "10"), rule("sum", RuleType.SUM_RANGE, "amount", "0", "100"),
            rule("avg", RuleType.AVG_RANGE, "amount", "0", "100"), rule("compare", RuleType.COMPARE_COLUMNS, "ends_at,id", ">", ""),
            reference(), rule("change", RuleType.ROW_COUNT_CHANGE, "", "10", "")
        ));
        long id = service.save(null, task("all-rules", rules), "dev");
        long run1 = service.start(id, 1, "dev");
        waitFor(run1);
        var first = mapper.results(run1);
        assertThat(first).hasSize(16);
        Map<String, Long> counts = new HashMap<>();
        for (var result : first) counts.put(result.getName(), result.getAnomalyCount());
        assertThat(counts).containsEntry("not-null", 0L).containsEntry("not-blank", 1L).containsEntry("unique", 2L).containsEntry("range", 1L)
            .containsEntry("length", 1L).containsEntry("regex", 1L).containsEntry("enum", 1L).containsEntry("nonnegative", 1L).containsEntry("positive", 1L)
            .containsEntry("future", 1L).containsEntry("rows", 0L).containsEntry("sum", 0L).containsEntry("avg", 0L).containsEntry("compare", 1L).containsEntry("reference", 1L).containsEntry("change", 0L);
        assertThat(first).filteredOn(r -> r.getType() == RuleType.ROW_COUNT_CHANGE).extracting(QualityResult::getStatus).containsExactly("WARNING");
        jdbc.update("INSERT INTO quality_fixture VALUES(2,'B',2,'ok','good',1,?,?)", now().minusMinutes(5), 4);
        long run2 = service.start(id, 1, "dev");
        waitFor(run2);
        assertThat(mapper.results(run2)).filteredOn(r -> r.getType() == RuleType.ROW_COUNT_CHANGE).extracting(QualityResult::getStatus).containsExactly("FAILED");
        long invalid = service.save(null, task("bad-column", List.of(rule("missing", RuleType.RANGE, "missing_column", "0", "1"))), "dev");
        long invalidRun = service.start(invalid, 1, "dev");
        waitFor(invalidRun);
        var error = mapper.results(invalidRun).getFirst();
        assertThat(error.getStatus()).isEqualTo("ERROR");
        assertThat(error.getMessage()).doesNotContain("password", "jdbc", "missing_column");
        String formHtml = mvc.perform(get("/quality/new").with(user("dev").roles("DEVELOPER")))
            .andExpect(status().isOk()).andReturn().getResponse().getContentAsString();
        assertThat(formHtml).contains(">规则严重级别</label>");
        writePreview("form.html", formHtml);

        String detailHtml = mvc.perform(get("/quality/" + id).with(user("dev").roles("DEVELOPER")))
            .andExpect(status().isOk()).andReturn().getResponse().getContentAsString();
        assertThat(detailHtml).contains("<th>规则严重级别</th>", ">严重</span>");
        writePreview("detail.html", detailHtml);

        String runHtml = mvc.perform(get("/quality/runs/" + run2).with(user("dev").roles("DEVELOPER")))
            .andExpect(status().isOk()).andExpect(content().contentTypeCompatibleWith("text/html"))
            .andReturn().getResponse().getContentAsString();
        assertThat(runHtml).contains("<th>规则严重级别</th>", "<th>规则状态</th>", ">严重</span>");
        writePreview("run.html", runHtml);

        String alertsHtml = mvc.perform(get("/quality/alerts").with(user("dev").roles("DEVELOPER")))
            .andExpect(status().isOk()).andReturn().getResponse().getContentAsString();
        assertThat(alertsHtml).contains("<th>质量运行状态</th>", ">异常</span>", ">执行失败</span>");
    }

    @Test
    void handlesFreshnessEmptyTablesAndRestrictsCustomSql() {
        QualityTask window = task("window", List.of(rule("window-rows", RuleType.ROW_COUNT, "", "0", "3")));
        window.setTimeColumn("occurred_at");
        window.setWindowHours(1);
        long windowId = service.save(null, window, "dev");
        long windowRun = service.start(windowId, 1, "dev");
        waitFor(windowRun);
        assertThat(mapper.results(windowRun)).singleElement().satisfies(r -> {
            assertThat(r.getStatus()).isEqualTo("PASSED");
            assertThat(r.getMetricValue()).isEqualByComparingTo("1");
        });
        long empty = service.save(null, task("empty-fresh", List.of(rule("fresh", RuleType.FRESHNESS, "occurred_at", "1", ""))), "dev");
        long run = service.start(empty, 1, "dev");
        waitFor(run);
        assertThat(mapper.results(run)).singleElement().satisfies(r -> {
            assertThat(r.getStatus()).isEqualTo("FAILED");
            assertThat(r.getAnomalyCount()).isEqualTo(1);
        });
        QualityTask custom = task("custom", List.of(rule("custom", RuleType.CUSTOM_SQL, "", "SELECT id FROM quality_fixture WHERE amount < 0", "")));
        long id = service.save(null, custom, "dev");
        long customRun = service.start(id, 1, "dev");
        waitFor(customRun);
        assertThat(mapper.results(customRun)).singleElement().satisfies(r -> assertThat(r.getAnomalyCount()).isEqualTo(1));
        QualityTask sourced = task("source-custom", custom.getRules());
        sourced.setSourceId(999L);
        assertThatIllegalArgumentException().isThrownBy(() -> service.save(null, sourced, "dev"));
        QualityTask multi = task("multi-custom", List.of(rule("multi", RuleType.CUSTOM_SQL, "", "SELECT 1; SELECT 2", "")));
        assertThatIllegalArgumentException().isThrownBy(() -> service.save(null, multi, "dev"));
    }

    private void waitFor(long runId) {
        long deadline = System.nanoTime() + 10_000_000_000L;
        while (System.nanoTime() < deadline) {
            if (!"RUNNING".equals(mapper.run(runId).getStatus())) return;
            try {
                Thread.sleep(50);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
                fail("quality scan interrupted");
            }
        }
        fail("quality scan did not finish within 10 seconds");
    }

    private static void writePreview(String name, String html) throws Exception {
        Path preview = Path.of("target", "quality-preview");
        Files.createDirectories(preview);
        Files.writeString(preview.resolve(name), html, StandardCharsets.UTF_8);
    }

    private static MockHttpServletRequestBuilder scanModeForm(String path, String mode) {
        return post(path).with(user("dev").roles("DEVELOPER")).with(csrf())
            .param("name", "scan mode").param("tableName", "quality_fixture").param("owner", "dev")
            .param("scanMode", mode).param("rules[0].name", "non-null code").param("rules[0].type", "NOT_NULL")
            .param("rules[0].columns", "code").param("rules[0].severity", "CRITICAL");
    }

    private static LocalDateTime now() {
        return LocalDateTime.now(TZ);
    }

    private static QualityTask task(String name, List<QualityRule> rules) {
        var t = new QualityTask();
        t.setName(name);
        t.setTableName(name.equals("empty-fresh") ? "quality_empty" : name.equals("window") ? "quality_window" : "quality_fixture");
        t.setOwner("dev");
        t.setDescription("");
        t.setCronExpression("");
        t.setTimeColumn("");
        t.setRules(new ArrayList<>(rules));
        return t;
    }

    private static QualityRule rule(String name, RuleType type, String columns, String one, String two) {
        var r = new QualityRule();
        r.setName(name);
        r.setType(type);
        r.setColumns(columns);
        r.setParameter1(one);
        r.setParameter2(two);
        r.setReferenceTable("");
        r.setReferenceColumn("");
        r.setTolerancePercent(BigDecimal.ZERO);
        r.setSeverity("CRITICAL");
        return r;
    }

    private static QualityRule reference() {
        var r = rule("reference", RuleType.REFERENCE, "ref_id", "", "");
        r.setReferenceTable("quality_reference");
        r.setReferenceColumn("id");
        return r;
    }
}
