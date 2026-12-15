(() => {
    const form = document.querySelector('[data-quality-form]');
    if (!form) {
        const metrics = document.querySelectorAll('[data-quality-metric-index]');
        const rows = document.querySelectorAll('table tbody tr');
        metrics.forEach(metric => {
            if (!metric.textContent.trim()) return;
            const row = rows[Number(metric.dataset.qualityMetricIndex)];
            const cell = row?.children[3];
            if (!cell) return;
            const value = document.createElement('div');
            value.className = 'small fg-2';
            value.textContent = `检测值：${metric.textContent}`;
            cell.append(value);
        });
        return;
    }
    const scanMode = form.querySelector('#scanMode');
    const windowFields = form.querySelector('[data-quality-window-fields]');
    const windowInputs = windowFields.querySelectorAll('input');
    const savedWindowHours = form.querySelector('#savedWindowHours');
    const refreshScanMode = () => {
        const incremental = scanMode.value === 'INCREMENTAL';
        windowFields.hidden = !incremental;
        windowInputs.forEach(input => {
            input.disabled = !incremental;
            input.required = incremental;
        });
        savedWindowHours.disabled = incremental;
    };
    scanMode.addEventListener('change', refreshScanMode);
    refreshScanMode();

    const rules = form.querySelector('[data-quality-rules]');
    const template = document.getElementById('quality-rule-template');
    const add = form.querySelector('[data-quality-add-rule]');
    const empty = form.querySelector('[data-quality-empty]');
    const hints = {
        NOT_NULL: '字段不可为 NULL；可填写多个逗号分隔字段。',
        NOT_BLANK: '字段不可为空字符串；可填写多个逗号分隔字段。',
        UNIQUE: '字段组合必须唯一；可填写多个逗号分隔字段。',
        RANGE: '参数 1 为最小值，参数 2 为最大值。',
        LENGTH: '参数 1 为最小长度，参数 2 为最大长度。',
        REGEX: '参数 1 为正则表达式。',
        ENUM: '参数 1 为允许值，每行一个。',
        NON_NEGATIVE: '字段值必须大于或等于 0。',
        POSITIVE: '字段值必须大于 0。',
        FUTURE_TIME: '字段时间不得晚于当前时间。',
        FRESHNESS: '参数 1 为最大允许延迟小时数。',
        ROW_COUNT: '参数 1 为最小行数，参数 2 为最大行数。',
        SUM_RANGE: '参数 1 为最小聚合值，参数 2 为最大聚合值。',
        AVG_RANGE: '参数 1 为最小平均值，参数 2 为最大平均值。',
        COMPARE_COLUMNS: '字段填写两个列名；参数 1 填比较运算符，例如 >=。',
        REFERENCE: '字段值须存在于同库引用表和引用字段。',
        ROW_COUNT_CHANGE: '参数 1 为允许的行数变化百分比。',
        CUSTOM_SQL: '参数 1 为返回异常行的 SELECT，仅支持 Doris。'
    };
    const twoParameters = new Set(['RANGE', 'LENGTH', 'ROW_COUNT', 'SUM_RANGE', 'AVG_RANGE']);
    const oneParameter = new Set(['REGEX', 'ENUM', 'FRESHNESS', 'COMPARE_COLUMNS', 'ROW_COUNT_CHANGE', 'CUSTOM_SQL']);
    const noColumns = new Set(['ROW_COUNT', 'ROW_COUNT_CHANGE', 'CUSTOM_SQL']);
    const multiColumns = new Set(['NOT_NULL', 'NOT_BLANK', 'UNIQUE']);
    const setVisible = (field, visible) => {
        if (field) field.closest('.md\\:col-3')?.classList.toggle('d-none', !visible);
    };
    const refreshRule = rule => {
        const type = rule.querySelector('[data-quality-type]');
        const value = type?.value || '';
        const optionHint = type?.selectedOptions[0]?.dataset.hint;
        const hint = rule.querySelector('[data-quality-hint]');
        if (hint) hint.textContent = optionHint || hints[value] || '选择规则类型后查看参数要求。';
        setVisible(rule.querySelector('[data-quality-param="one"]'), twoParameters.has(value) || oneParameter.has(value));
        setVisible(rule.querySelector('[data-quality-param="two"]'), twoParameters.has(value));
        setVisible(rule.querySelector('[data-quality-picker="columns"]'), !noColumns.has(value));
        setVisible(rule.querySelector('[data-quality-reference="table"]'), value === 'REFERENCE');
        setVisible(rule.querySelector('[data-quality-reference="column"]'), value === 'REFERENCE');
    };
    const reindex = () => {
        const items = [...rules.querySelectorAll('[data-quality-rule]')];
        items.forEach((rule, index) => {
            const title = rule.querySelector('strong');
            if (title) title.textContent = `规则 ${index + 1}`;
            rule.querySelectorAll('[data-quality-field]').forEach(field => {
                field.name = `rules[${index}].${field.dataset.qualityField}`;
            });
            rule.querySelectorAll('input[name], select[name], textarea[name]').forEach(field => {
                const match = field.name.match(/^rules\[\d+\]\.(.+)$/);
                if (match) field.name = `rules[${index}].${match[1]}`;
            });
            rule.querySelectorAll('input[name], select[name], textarea[name]').forEach(field => {
                field.id = `quality-rule-${index}-${field.name.split('.').at(-1)}`;
                const label = field.parentElement?.querySelector('label');
                if (label) label.htmlFor = field.id;
            });
            refreshRule(rule);
        });
        if (empty) empty.classList.toggle('d-none', items.length > 0);
        if (add) add.disabled = items.length >= 30;
    };

    const source = form.querySelector('#sourceId');
    const table = form.querySelector('#tableName');
    const time = form.querySelector('#timeColumn');
    const pickers = new WeakMap();
    const columnRequests = new Map();
    const bootstrapReady = import('../vendor/bootstrap/bootstrap.bundle.min.js');
    let tableRequest;
    const ruleType = rule => rule.querySelector('[data-quality-type]').value;

    const createFieldMenu = (select, values, setValues) => {
        // Bootstrap 6 alpha's Combobox registers a second Menu on its own toggle.
        // Bind only Menu and keep the selected values in the form's bound input.
        const wrapper = document.createElement('div');
        wrapper.className = 'position-relative';
        wrapper.innerHTML = `
            <button type="button" class="form-control form-control-caret combobox-toggle pe-5"
                    aria-haspopup="listbox" aria-expanded="false">
                <span class="combobox-value d-block text-truncate"></span>
            </button>
            <div class="menu w-100" role="listbox" aria-multiselectable="true"></div>`;
        select.after(wrapper);
        const [button, menu] = wrapper.children;
        const summary = button.firstElementChild;
        let instance;
        let renderedNames, renderedExtras;
        bootstrapReady.then(({Menu}) => {
            if (wrapper.isConnected) instance = Menu.getOrCreateInstance(button, {autoClose: 'outside'});
        });
        button.addEventListener('click', () => instance?.toggle());
        // Only delegate navigation within the list to Bootstrap. Its Home/End handler
        // expects the focused element to be inside a menu, which the toggle isn't.
        button.addEventListener('keydown', event => {
            if (event.key === 'Escape') instance?.hide();
            if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
            event.preventDefault();
            instance?.show();
            const options = menu.querySelectorAll('button:enabled');
            options[event.key === 'ArrowDown' ? 0 : options.length - 1]?.focus();
        });
        menu.addEventListener('click', event => {
            const item = event.target.closest('button[data-bs-value]');
            if (!item || item.disabled) return;
            const chosen = values();
            const value = item.dataset.bsValue;
            setValues(chosen.includes(value) ? chosen.filter(name => name !== value) : [...chosen, value]);
        });
        menu.addEventListener('keydown', event => {
            if (event.key === 'Tab') instance?.hide();
        });

        return {
            button,
            render(inputId, label, visible, names, chosen, limit) {
                if (!visible) {
                    instance?.hide();
                    wrapper.classList.add('d-none');
                    return;
                }
                wrapper.classList.remove('d-none');
                button.id = inputId + '-multiselect';
                summary.id = button.id + '-value';
                menu.id = button.id + '-menu';
                label.id = inputId + '-label';
                button.setAttribute('aria-controls', menu.id);
                button.setAttribute('aria-labelledby', label.id + ' ' + summary.id);
                menu.setAttribute('aria-labelledby', label.id);
                const extras = chosen.filter(name => !names.includes(name));
                const extraValues = extras.join(',');
                if (names !== renderedNames || extraValues !== renderedExtras) {
                    renderedNames = names;
                    renderedExtras = extraValues;
                    const options = new Set([...names, ...extras]);
                    menu.replaceChildren(...Array.from(options, name => {
                        const option = document.createElement('button');
                        option.type = 'button';
                        option.className = 'menu-item';
                        option.dataset.bsValue = name;
                        option.setAttribute('role', 'option');
                        option.textContent = name;
                        const check = document.createElement('span');
                        check.className = 'menu-item-check';
                        check.setAttribute('aria-hidden', 'true');
                        check.textContent = '✓';
                        option.append(check);
                        return option;
                    }));
                }
                for (const option of menu.children) {
                    const selected = chosen.includes(option.dataset.bsValue);
                    option.classList.toggle('selected', selected);
                    if (option.getAttribute('aria-selected') !== String(selected))
                        option.setAttribute('aria-selected', String(selected));
                    const disabled = !selected && chosen.length >= limit;
                    if (option.disabled !== disabled) option.disabled = disabled;
                }
                const showCount = limit !== 2 && chosen.length > 1;
                summary.textContent = showCount ? '已选 ' + chosen.length + ' 个字段' : chosen.join(' → ') || '请选择字段';
                summary.classList.toggle('combobox-placeholder', !chosen.length);
                button.title = chosen.join('、');
            },
            dispose() {
                instance?.dispose();
            }
        };
    };

    const createPicker = input => {
        const kind = input.dataset.qualityPicker;
        const noun = kind.endsWith('table') ? '表' : '字段';
        const label = input.parentElement.querySelector('label');
        const select = document.createElement('select');
        select.className = 'form-control';
        const toggle = document.createElement('button');
        toggle.type = 'button';
        toggle.className = 'btn-link theme-primary btn-sm px-0';
        const status = document.createElement('div');
        status.className = 'form-text';
        status.setAttribute('role', 'status');
        input.after(select, toggle, status);

        let names = [];
        let request;
        let manual = false;
        let fieldMenu;
        let renderedNames, renderedValue, renderedLimit, renderedChoice;
        const limit = () => {
            if (kind !== 'columns') return 1;
            const type = ruleType(input.closest('[data-quality-rule]'));
            if (type === 'COMPARE_COLUMNS') return 2;
            return multiColumns.has(type) ? 10 : 1;
        };
        const values = () => (limit() === 1 ? [input.value] : input.value.split(','))
            .map(value => value.trim()).filter(Boolean);
        const setValues = chosen => {
            input.value = chosen.join(',');
            input.dispatchEvent(new Event('change', {bubbles: true}));
        };
        const render = () => {
            const choose = names.length > 0 && !manual;
            const count = limit();
            const showMulti = choose && count > 1;
            const showSingle = choose && !showMulti;
            const chosen = values();
            const savedValue = input.value;
            select.id = input.id + '-options';
            // Keep the bound input as the single submitted value in either mode.
            input.type = choose ? 'hidden' : 'text';
            input.value = savedValue;
            if (showMulti && !fieldMenu) fieldMenu = createFieldMenu(select, values, setValues);
            fieldMenu?.render(input.id, label, showMulti, names, chosen, count);
            label.htmlFor = showMulti ? fieldMenu.button.id : showSingle ? select.id : input.id;
            select.required = showSingle && input.required;
            select.disabled = !showSingle || input.disabled;
            if (names === renderedNames && savedValue === renderedValue && count === renderedLimit && choose === renderedChoice)
                return;
            renderedNames = names;
            renderedValue = savedValue;
            renderedLimit = count;
            renderedChoice = choose;
            select.classList.toggle('d-none', !showSingle);
            if (showSingle) {
                select.replaceChildren(new Option('请选择' + noun, ''));
                names.forEach(name => select.add(new Option(name, name)));
                if (chosen.length) {
                    if (!names.includes(chosen[0])) select.add(new Option(chosen[0], chosen[0]));
                    select.value = chosen[0];
                }
            }
            toggle.classList.toggle('d-none', !names.length);
            toggle.textContent = choose ? '手动填写' : '从列表选择';
            toggle.setAttribute('aria-label', toggle.textContent + label.textContent);
        };

        input.addEventListener('input', () => { manual = true; });
        input.addEventListener('change', render);
        select.addEventListener('change', () => {
            setValues(select.value ? [select.value] : []);
        });
        toggle.addEventListener('click', () => {
            manual = !manual;
            render();
            (manual ? input : limit() > 1 ? fieldMenu.button : select).focus();
        });
        return {
            dispose() {
                fieldMenu?.dispose();
            },
            reset() {
                input.value = '';
                manual = false;
            },
            show(nextRequest) {
                if (request === nextRequest) {
                    render();
                    return;
                }
                request = nextRequest;
                names = [];
                status.textContent = request ? '正在加载' + noun + '…' : '';
                render();
                nextRequest?.then(result => {
                    if (request !== nextRequest || !input.isConnected) return;
                    names = result || [];
                    status.textContent = result === null ? noun + '列表加载失败，可手动填写。'
                        : result.length ? '' : '没有可选' + noun + '，可手动填写。';
                    render();
                });
            }
        };
    };

    const picker = input => {
        if (!pickers.has(input)) pickers.set(input, createPicker(input));
        return pickers.get(input);
    };
    const fetchNames = async tableName => {
        const url = new URL(form.dataset.qualitySchemaUrl, window.location.href);
        if (source.value) url.searchParams.set('sourceId', source.value);
        if (tableName) url.searchParams.set('table', tableName);
        try {
            const names = await window.platformFeedback.json(url, {headers: {Accept: 'application/json'}});
            return Array.isArray(names) ? names : null;
        } catch {
            return null;
        }
    };
    const columnsFor = input => {
        const name = input.value.trim();
        if (!name) return undefined;
        if (!columnRequests.has(name)) columnRequests.set(name, fetchNames(name));
        return columnRequests.get(name);
    };
    const refreshPickers = () => {
        picker(table).show(tableRequest);
        const columns = columnsFor(table);
        picker(time).show(columns);
        rules.querySelectorAll('[data-quality-rule]').forEach(rule => {
            const type = ruleType(rule);
            const fields = rule.querySelector('[data-quality-picker="columns"]');
            const refTable = rule.querySelector('[data-quality-picker="reference-table"]');
            const refColumn = rule.querySelector('[data-quality-picker="reference-column"]');
            picker(fields).show(noColumns.has(type) ? undefined : columns);
            picker(refTable).show(type === 'REFERENCE' ? tableRequest : undefined);
            picker(refColumn).show(type === 'REFERENCE' ? columnsFor(refTable) : undefined);
        });
    };

    form.addEventListener('change', event => {
        const input = event.target;
        if (input === source) {
            form.querySelectorAll('[data-quality-picker]').forEach(field => picker(field).reset());
            columnRequests.clear();
            tableRequest = fetchNames();
        } else if (input === table) {
            picker(time).reset();
            rules.querySelectorAll('[data-quality-picker="columns"]').forEach(field => picker(field).reset());
        } else if (input.matches('[data-quality-picker="reference-table"]')) {
            picker(input.closest('[data-quality-rule]').querySelector('[data-quality-picker="reference-column"]')).reset();
        } else if (input !== scanMode && !input.matches('[data-quality-type]')) {
            return;
        }
        refreshPickers();
    });

    add?.addEventListener('click', () => {
        if (!template || rules.querySelectorAll('[data-quality-rule]').length >= 30) return;
        window.platformFeedback.clear('quality-empty');
        rules.append(template.content.cloneNode(true));
        rules.querySelector('[data-quality-rule]:last-of-type [data-quality-field="severity"]')?.setAttribute('value', 'CRITICAL');
        const severity = rules.querySelector('[data-quality-rule]:last-of-type [data-quality-field="severity"]');
        if (severity) severity.value = 'CRITICAL';
        reindex();
        refreshPickers();
        rules.querySelector('[data-quality-rule]:last-of-type input')?.focus();
    });
    rules.addEventListener('click', event => {
        const button = event.target.closest('[data-quality-remove]');
        if (!button) return;
        const rule = button.closest('[data-quality-rule]');
        picker(rule.querySelector('[data-quality-picker="columns"]')).dispose();
        rule.remove();
        reindex();
        refreshPickers();
    });
    rules.addEventListener('change', event => {
        if (event.target.matches('[data-quality-type]')) refreshRule(event.target.closest('[data-quality-rule]'));
    });
    reindex();
    tableRequest = fetchNames();
    refreshPickers();

    const progress = form.querySelector('.pipeline-wizard-steps');
    const steps = [...progress.querySelectorAll('[data-wizard-target]')];
    const basics = form.querySelector('[data-wizard-step="1"]');
    const scanRules = form.querySelector('[data-wizard-step="2"]');
    const next = form.querySelector('[data-wizard-next]');
    const back = form.querySelector('[data-wizard-back]');
    const save = form.querySelector('[type="submit"]');

    const showStep = (step, focus = true) => {
        basics.hidden = next.hidden = step !== 1;
        scanRules.hidden = back.hidden = save.hidden = step !== 2;
        steps.forEach(button => {
            const target = Number(button.dataset.wizardTarget);
            button.setAttribute('aria-current', target === step ? 'step' : 'false');
            button.classList.toggle('is-complete', target < step);
        });
        if (focus) {
            const panel = step === 1 ? basics : scanRules;
            panel.querySelector('[tabindex="-1"]').focus({preventScroll: true});
            progress.scrollIntoView({block: 'nearest'});
        }
    };
    const validate = panel => {
        // Include the current table/field pickers and any dynamically added rules.
        const invalid = panel.querySelector(':invalid');
        if (!invalid) return true;
        if (panel.hidden) showStep(Number(panel.dataset.wizardStep));
        invalid.reportValidity();
        return false;
    };
    const navigate = step => {
        if (step === 2 && !validate(basics)) return;
        showStep(step);
    };
    steps.forEach(button => button.addEventListener('click', () => navigate(Number(button.dataset.wizardTarget))));
    next.addEventListener('click', () => navigate(2));
    back.addEventListener('click', () => navigate(1));
    form.noValidate = true;
    form.addEventListener('submit', event => {
        if (!basics.hidden) {
            event.preventDefault();
            navigate(2);
        } else if (!validate(basics) || !validate(scanRules)) {
            event.preventDefault();
        } else if (!rules.childElementCount) {
            event.preventDefault();
            window.platformFeedback.show(empty.textContent.trim(), {key: 'quality-empty'});
            add.focus();
        }
    });
    showStep(form.dataset.initialStep === '2' && !basics.querySelector(':invalid') ? 2 : 1, false);
    progress.hidden = false;
})();
