(() => {
    const form = document.querySelector('[data-metric-form]');
    if (!form) return;

    const fields = [...form.querySelectorAll('input:not([type="hidden"]), select, textarea')];
    const feedback = new Map();
    for (const field of fields) {
        const message = document.getElementById(field.id.replace(/-display$/, '') + '-error');
        if (!message) continue;
        feedback.set(field, message);
        const help = field.getAttribute('aria-describedby');
        field.setAttribute('aria-describedby', help ? help + ' ' + message.id : message.id);
        if (!message.hidden) setError(field, message.textContent);
    }

    function setError(field, message) {
        const element = feedback.get(field);
        element.textContent = message;
        element.hidden = !message;
        field.classList.toggle('is-invalid', Boolean(message));
        if (message) field.setAttribute('aria-invalid', 'true');
        else field.removeAttribute('aria-invalid');
    }

    function validationMessage(field) {
        const { validity } = field;
        const label = field.labels[0]?.textContent.trim().replace('（可选）', '');
        if (field.type === 'number' && (validity.badInput || validity.rangeUnderflow || validity.rangeOverflow
            || (field.value && !/^\d+$/.test(field.value)))) {
            return `请输入 ${field.min} 到 ${field.max} 之间的整数。`;
        }
        if (field.required && !field.value.trim()) {
            return (field.tagName === 'SELECT' ? '请选择' : '请输入') + label + '。';
        }
        if (validity.patternMismatch) return field.dataset.patternMessage;
        if (field.maxLength > 0 && field.value.length > field.maxLength) {
            return `${label}最多 ${field.maxLength} 个字符。`;
        }
        return field.validationMessage;
    }

    function validate(panels) {
        let firstInvalid = null;
        for (const field of fields) {
            if (!field.willValidate || !panels.includes(field.closest('[data-wizard-step]'))) continue;
            const message = validationMessage(field);
            if (!message) continue;
            setError(field, message);
            firstInvalid ??= field;
        }
        return firstInvalid;
    }

    form.noValidate = true;
    form.addEventListener('input', ({ target }) => {
        if (feedback.has(target) && target.hasAttribute('aria-invalid')) {
            setError(target, validationMessage(target));
        }
    });
    function focusServerError() {
        fields.find(field => field.hasAttribute('aria-invalid') && !field.closest('[hidden]'))?.focus();
    }

    const progress = form.querySelector('[data-metric-progress]');
    const panels = [...form.querySelectorAll('[data-wizard-step]')];
    if (!progress) {
        form.addEventListener('submit', event => {
            const invalid = validate(panels);
            if (invalid) {
                event.preventDefault();
                invalid.focus();
            }
        });
        focusServerError();
        return;
    }

    const stepButtons = [...progress.querySelectorAll('[data-wizard-target]')];
    const configurations = [...form.querySelectorAll('[data-metric-section]')];
    const type = form.querySelector('[data-metric-type]');
    const back = form.querySelector('[data-metric-back]');
    const submit = form.querySelector('[data-metric-submit]');
    let currentStep = 1;

    function updateConfiguration() {
        configurations.forEach(configuration => {
            const active = configuration.dataset.metricSection === type.value;
            configuration.hidden = !active;
            configuration.querySelector('fieldset').disabled = !active;
        });
    }

    function showStep(step) {
        currentStep = step;
        panels.forEach((panel, index) => { panel.hidden = index + 1 !== step; });
        stepButtons.forEach((button, index) => {
            button.setAttribute('aria-current', index + 1 === step ? 'step' : 'false');
            button.classList.toggle('is-complete', index + 1 < step);
        });
        back.hidden = step === 1;
        submit.textContent = step === panels.length ? '保存指标' : '下一步';
    }

    function validateSteps(throughStep) {
        const invalid = validate(panels.slice(0, throughStep));
        if (!invalid) return true;
        showStep(Number(invalid.closest('[data-wizard-step]').dataset.wizardStep));
        invalid.focus();
        return false;
    }

    function navigate(step) {
        if (step === currentStep || (step > currentStep && !validateSteps(step - 1))) return;
        showStep(step);
        panels[step - 1].querySelector('article:not([hidden]) h2').focus();
    }

    type.addEventListener('change', updateConfiguration);
    stepButtons.forEach(button => button.addEventListener('click', () => navigate(Number(button.dataset.wizardTarget))));
    back.addEventListener('click', () => navigate(currentStep - 1));
    form.addEventListener('submit', event => {
        if (currentStep < panels.length) {
            event.preventDefault();
            navigate(currentStep + 1);
        } else if (!validateSteps(panels.length)) {
            event.preventDefault();
        }
    });

    updateConfiguration();
    const errorStep = Number(form.dataset.metricErrorStep ?? 1);
    const invalidBasic = errorStep === 2 && validate([panels[0]]);
    showStep(invalidBasic ? 1 : errorStep);
    progress.hidden = false;
    submit.hidden = false;
    focusServerError();
})();
