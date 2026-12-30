/* Локальная обработка HTML-полей; содержимое ввода никуда не передаётся. */
(() => {
    "use strict";
    const core = globalThis.NPPuntoCore;
    if (!core || !globalThis.chrome?.storage?.local) return;

    const defaults = {
        enabled: false, rulesEnabled: true, learnManual: false,
        words: core.defaultWords, learnedWords: [], rules: [],
        excludedHosts: [],
    };
    let settings = { ...defaults };
    let lastChange = null;
    let applyingCorrection = false;
    let pendingManualLayout = null;

    function refresh() {
        chrome.storage.local.get(defaults, result => {
            if (chrome.runtime?.lastError) return;
            settings = { ...defaults, ...result };
        });
    }
    refresh();
    chrome.storage.onChanged.addListener((changes, area) => {
        if (area !== "local") return;
        for (const [key, change] of Object.entries(changes)) {
            if (Object.hasOwn(defaults, key)) settings[key] = change.newValue ?? defaults[key];
        }
    });

    function disabledOnThisSite() {
        return core.isExcludedHost(location.hostname, settings.excludedHosts);
    }

    // Only the desired input language is passed to the local native bridge.
    // No typed words, form values, URL or clipboard contents are transmitted.
    function targetInputLayout(original, corrected) {
        function scriptOf(text) {
            const en = (String(text).match(/[a-z]/gi) || []).length;
            const ru = (String(text).match(/[а-яё]/gi) || []).length;
            return ru && !en ? "ru" : en && !ru ? "en" : null;
        }
        const before = scriptOf(original);
        const after = scriptOf(corrected);
        return before && after && before !== after ? after : null;
    }

    function syncInputLayout(original, corrected) {
        requestInputLayout(targetInputLayout(original, corrected));
    }

    function requestInputLayout(language, onResult = null) {
        if (!language || typeof chrome.runtime?.sendMessage !== "function" ||
            (typeof document.hasFocus === "function" && !document.hasFocus())) {
            if (onResult) onResult(null);
            return;
        }
        try {
            chrome.runtime.sendMessage({
                action: "np-punto-switch-layout", language,
            }, response => {
                const failed = !!chrome.runtime?.lastError;
                if (onResult) onResult(failed ? null : response);
            });
        } catch (_error) {
            // An uninstalled or stopped native host must never break typing.
            if (onResult) onResult(null);
        }
    }

    function editingTarget(event) {
        const path = typeof event.composedPath === "function" ? event.composedPath() : [event.target];
        const target = path.find(node => node instanceof HTMLElement &&
            (node instanceof HTMLInputElement || node instanceof HTMLTextAreaElement ||
             node.isContentEditable));
        if (!target || disabledOnThisSite()) return null;
        if (target.closest("[data-np-punto-off], pre, code, [role='code'], [aria-readonly='true']")) return null;
        if (target instanceof HTMLInputElement) {
            const type = (target.type || "text").toLowerCase();
            if (!["text", "search"].includes(type) || target.readOnly || target.disabled) return null;
            const autocomplete = (target.autocomplete || "").toLowerCase();
            if (/password|one-time-code|cc-|off-secret/u.test(autocomplete)) return null;
            return target;
        }
        if (target instanceof HTMLTextAreaElement) {
            if (target.readOnly || target.disabled) return null;
            return target;
        }
        const editor = target.closest("[contenteditable]");
        if (!editor || editor.getAttribute("contenteditable") === "false" ||
            editor.closest("[role='code'], [data-np-punto-off]")) return null;
        return editor;
    }

    function isPlainField(field) {
        return field instanceof HTMLInputElement || field instanceof HTMLTextAreaElement;
    }

    function fieldStillFocused(field) {
        if (field.isConnected === false ||
            (typeof document.hasFocus === "function" && !document.hasFocus())) return false;
        // document.activeElement points to the host of a focused Shadow DOM input.
        const root = field.getRootNode?.() || document;
        const active = root.activeElement;
        return active === undefined || active === field ||
            (!!active && !!field.contains?.(active));
    }

    function dispatchInput(field, text) {
        field.dispatchEvent(new InputEvent("input", {
            bubbles: true, composed: true, inputType: "insertReplacementText", data: text,
        }));
    }

    function setPlainText(field, start, end, replacement) {
        const before = field.value.slice(start, end);
        field.setRangeText(replacement, start, end, "end");
        dispatchInput(field, replacement);
        return before;
    }

    function saveUndo(field, start, before, after, textNode = null) {
        lastChange = { field, start, before, after, textNode, when: Date.now() };
    }

    function autoReplacePlain(field, separator) {
        const caret = field.selectionStart;
        if (caret === null || caret !== field.selectionEnd) return false;
        const prefix = field.value.slice(0, caret);
        const found = core.findReplacement(prefix, { ...settings, autoEnabled: settings.enabled });
        if (!found || found.reason === "rule") return false;
        const original = found.before + separator;
        const replacement = found.replacement +
            (found.reason === "rule" ? separator :
                core.correctedSeparator(separator, found.before, found.replacement));
        setPlainText(field, found.start, caret, replacement);
        saveUndo(field, found.start, original, replacement);
        syncInputLayout(found.before, found.replacement);
        return true;
    }

    function singleNodeSelection(editor) {
        const selection = document.getSelection();
        if (!selection || selection.rangeCount !== 1) return null;
        const range = selection.getRangeAt(0);
        const node = range.startContainer;
        if (node !== range.endContainer || node.nodeType !== Node.TEXT_NODE ||
            !editor.contains(node)) return null;
        return { range, node };
    }

    function replaceEditableRange(editor, replaceRange, replacement, undoBefore = null) {
        // В ProseMirror используем команду редактора, чтобы его модель
        // обновилась вместе с DOM. Прямое изменение TextNode недопустимо.
        const selection = document.getSelection();
        if (!selection || selection.rangeCount !== 1) return false;
        const savedRange = selection.getRangeAt(0).cloneRange();
        const previousText = replaceRange.toString();
        if (!previousText || previousText.length > 10000) return false;
        selection.removeAllRanges();
        selection.addRange(replaceRange);
        let inserted = false;
        try {
            applyingCorrection = true;
            inserted = document.execCommand("insertText", false, replacement) === true;
        } catch (_error) {
            inserted = false;
        } finally {
            applyingCorrection = false;
            if (!inserted) {
                selection.removeAllRanges();
                selection.addRange(savedRange);
            }
        }
        if (!inserted) return false;
        const after = singleNodeSelection(editor);
        const start = after ? after.range.startOffset - replacement.length : -1;
        if (after && after.range.collapsed && start >= 0) {
            saveUndo(editor, start,
                undoBefore === null ? previousText : undoBefore, replacement, after.node);
        } else {
            lastChange = null;
        }
        return true;
    }

    function replaceInEditable(editor, info, start, end, replacement, undoBefore = null) {
        const replaceRange = info.range.cloneRange();
        replaceRange.setStart(info.node, start);
        replaceRange.setEnd(info.node, end);
        return replaceEditableRange(editor, replaceRange, replacement, undoBefore);
    }

    function richRangeBeforeCaret(editor, matchPrefix = prefix =>
        core.findRunBeforeCaret(prefix, prefix.length)) {
        // ChatGPT иногда ставит каретку на границу <p>/<span> или делит
        // одно слово между несколькими TextNode. Одноузловый путь выше
        // такую позицию не видит.
        const selection = document.getSelection();
        if (!selection || selection.rangeCount !== 1) return null;
        const caret = selection.getRangeAt(0);
        if (!caret.collapsed || !editor.contains(caret.startContainer)) return null;
        let block = caret.startContainer.nodeType === Node.TEXT_NODE
            ? caret.startContainer.parentElement : caret.startContainer;
        if (!block) return null;
        while (block !== editor &&
               !block.matches?.("p, li, h1, h2, h3, h4, h5, h6, blockquote")) {
            block = block.parentElement;
            if (!block) return null;
        }
        const prefixRange = caret.cloneRange();
        prefixRange.selectNodeContents(block);
        prefixRange.setEnd(caret.startContainer, caret.startOffset);
        const prefix = prefixRange.toString();
        if (!prefix || prefix.length > 10000) return null;
        const found = matchPrefix(prefix);
        if (!found || !Number.isInteger(found.start) ||
            found.start < 0 || found.start >= prefix.length ||
            found.before !== prefix.slice(found.start) ||
            (found.end !== undefined && found.end !== prefix.length)) return null;

        // Отсчитываем начало фрагмента по текстовым узлам внутри текущего
        // абзаца; за границы абзаца и защищённых HTML-элементов не выходим.
        const nodes = [];
        function collect(node) {
            if (node.nodeType === Node.TEXT_NODE) {
                nodes.push(node);
                return;
            }
            if (node !== block && node.matches?.(
                "pre, code, [role='code'], [data-np-punto-off], [contenteditable='false']"
            )) return;
            for (const child of node.childNodes || []) collect(child);
        }
        collect(block);
        let remaining = found.start;
        let startNode = null, offset = 0;
        for (const node of nodes) {
            if (remaining <= node.data.length) {
                startNode = node;
                offset = remaining;
                break;
            }
            remaining -= node.data.length;
        }
        if (!startNode) return null;
        const replacementRange = caret.cloneRange();
        try {
            replacementRange.setStart(startNode, offset);
        } catch (_error) {
            return null;
        }
        // В том числе защищаемся от расхождения Range.toString()
        // и последовательности текстовых узлов с <br> или виджетами.
        if (replacementRange.toString() !== found.before) return null;
        return { range: replacementRange, found };
    }

    function autoReplaceEditable(editor, separator) {
        const matched = richRangeBeforeCaret(editor, prefix => {
            const found = core.findReplacement(prefix, {
                ...settings, autoEnabled: settings.enabled,
            });
            // Правила выполняются после нативного ввода разделителя:
            // ProseMirror должен сначала обработать событие клавиатуры.
            return found?.reason === "rule" ? null : found;
        });
        if (matched) {
            const found = matched.found;
            const replacement = found.replacement +
                core.correctedSeparator(separator, found.before, found.replacement);
            const changed = replaceEditableRange(editor, matched.range, replacement,
                found.before + separator);
            if (changed) syncInputLayout(found.before, found.replacement);
            return changed;
        }
        // Совместимость с простыми одноузловыми contenteditable, включая
        // редакторы без стандартной структуры абзаца ProseMirror.
        const info = singleNodeSelection(editor);
        if (!info || !info.range.collapsed) return false;
        const found = core.findReplacement(info.node.data.slice(0, info.range.startOffset), {
            ...settings, autoEnabled: settings.enabled,
        });
        if (!found || found.reason === "rule") return false;
        const replacement = found.replacement +
            core.correctedSeparator(separator, found.before, found.replacement);
        const changed = replaceInEditable(editor, info, found.start, info.range.startOffset,
            replacement, found.before + separator);
        if (changed) syncInputLayout(found.before, found.replacement);
        return changed;
    }

    function matchesInsertedSeparator(actual, separator) {
        // Chrome может заменять пробел на U+00A0 в contenteditable,
        // а InputEvent.data при этом содержит обычный U+0020.
        return actual === separator ||
            ((separator === " " || separator === "\u00a0") &&
                (actual === " " || actual === "\u00a0"));
    }

    function replaceAfterNativeInput(field, separator) {
        // В сложных редакторах нативная вставка должна завершиться до запуска
        // execCommand: изменение прямо из beforeinput может быть отклонено.
        if (isPlainField(field)) {
            const caret = field.selectionStart;
            if (caret === null || caret !== field.selectionEnd || caret < 1 ||
                !matchesInsertedSeparator(field.value[caret - 1], separator)) return false;
            const prefix = field.value.slice(0, caret - 1);
            const found = core.findReplacement(prefix, {
                ...settings, autoEnabled: settings.enabled,
            });
            if (!found) return false;
            const replacement = found.replacement +
                (found.reason === "rule" ? separator :
                    core.correctedSeparator(separator, found.before, found.replacement));
            const original = field.value.slice(found.start, caret);
            setPlainText(field, found.start, caret, replacement);
            saveUndo(field, found.start, original, replacement);
            syncInputLayout(found.before, found.replacement);
            return true;
        }

        const matched = richRangeBeforeCaret(field, prefix => {
            if (!prefix || !matchesInsertedSeparator(prefix.at(-1), separator)) return null;
            const actualSeparator = prefix.at(-1);
            const found = core.findReplacement(prefix.slice(0, -1), {
                ...settings, autoEnabled: settings.enabled,
            });
            if (!found) return null;
            return { ...found, before: found.before + actualSeparator };
        });
        if (matched) {
            const found = matched.found;
            const original = found.before;
            const replacement = found.replacement +
                (found.reason === "rule" ? separator :
                    core.correctedSeparator(separator, original.slice(0, -1), found.replacement));
            const changed = replaceEditableRange(field, matched.range, replacement);
            if (changed) syncInputLayout(found.before, found.replacement);
            return changed;
        }
        const info = singleNodeSelection(field);
        if (!info || !info.range.collapsed) return false;
        const caret = info.range.startOffset;
        if (caret < 1 ||
            !matchesInsertedSeparator(info.node.data[caret - 1], separator)) return false;
        const found = core.findReplacement(info.node.data.slice(0, caret - 1), {
            ...settings, autoEnabled: settings.enabled,
        });
        if (!found) return false;
        const replacement = found.replacement +
            (found.reason === "rule" ? separator :
                core.correctedSeparator(separator, found.before, found.replacement));
        const changed = replaceInEditable(field, info, found.start, caret, replacement);
        if (changed) syncInputLayout(found.before, found.replacement);
        return changed;
    }

    document.addEventListener("input", event => {
        if (applyingCorrection || event.isComposing || event.inputType !== "insertText" ||
            typeof event.data !== "string" ||
            !/^[ \u00a0.,!?;:&@#$^|~]$/u.test(event.data) ||
            !(settings.enabled || settings.rulesEnabled)) return;
        const field = editingTarget(event);
        if (!field) return;
        const separator = event.data;
        // Нулевая отложенная задача исполняется после завершения штатных
        // обработчиков ввода редактора (ProseMirror/React и прочие).
        setTimeout(() => {
            if (applyingCorrection || !(settings.enabled || settings.rulesEnabled) ||
                !fieldStillFocused(field)) return;
            try {
                // A page may disable, detach or protect the field in its native input
                // handler before the deferred expansion runs.
                if (editingTarget({target: field}) !== field) return;
                replaceAfterNativeInput(field, separator);
            } catch (_error) {
                // Никакой отправки введённого текста или тихой перезаписи.
            }
        }, 0);
    }, true);

    document.addEventListener("beforeinput", event => {
        if (applyingCorrection) return;
        if (event.isTrusted) lastChange = null;
        if (!(settings.enabled || settings.rulesEnabled) || event.defaultPrevented || event.isComposing ||
            event.inputType !== "insertText" || typeof event.data !== "string" ||
            !/^[ \u00a0.,!?;:&@#$^|~]$/u.test(event.data)) return;
        const field = editingTarget(event);
        if (!field) return;
        let didReplace = false;
        try {
            didReplace = isPlainField(field)
                ? autoReplacePlain(field, event.data)
                : autoReplaceEditable(field, event.data);
        } catch (_error) {
            // Нестандартный редактор может отвергнуть изменение; штатный ввод остаётся.
            return;
        }
        if (didReplace) event.preventDefault();
    }, true);

    function manuallyConvert(field) {
        if (isPlainField(field)) {
            const start = field.selectionStart, end = field.selectionEnd;
            if (start === null || end === null || end <= start || end - start > 10000) return false;
            const source = field.value.slice(start, end);
            const converted = core.convertText(source);
            if (source === converted) return false;
            setPlainText(field, start, end, converted);
            saveUndo(field, start, source, converted);
            learn(source, converted);
            return { language: targetInputLayout(source, converted) };
        }
        const selection = document.getSelection();
        if (!selection || selection.rangeCount !== 1) return false;
        const range = selection.getRangeAt(0);
        if (range.collapsed || !field.contains(range.startContainer) ||
            !field.contains(range.endContainer)) return false;
        const source = range.toString();
        if (!source || source.length > 10000 || /[\r\n]/u.test(source)) return false;
        const converted = core.convertText(source);
        if (source === converted) return false;
        if (!replaceEditableRange(field, range.cloneRange(), converted)) return false;
        learn(source, converted);
        return { language: targetInputLayout(source, converted) };
    }

    function manuallyConvertBeforeCaret(field) {
        if (isPlainField(field)) {
            const caret = field.selectionStart;
            if (caret === null || caret !== field.selectionEnd) return false;
            const found = core.findRunBeforeCaret(field.value, caret);
            if (!found) return false;
            setPlainText(field, found.start, found.end, found.replacement);
            saveUndo(field, found.start, found.before, found.replacement);
            return { language: targetInputLayout(found.before, found.replacement) };
        }
        const multi = richRangeBeforeCaret(field);
        if (multi) {
            if (!replaceEditableRange(field, multi.range,
                multi.found.replacement, multi.found.before)) return false;
            return { language: targetInputLayout(multi.found.before, multi.found.replacement) };
        }
        const info = singleNodeSelection(field);
        if (!info || !info.range.collapsed) return false;
        const found = core.findRunBeforeCaret(info.node.data, info.range.startOffset);
        if (!found || !replaceInEditable(field, info,
            found.start, found.end, found.replacement)) return false;
        return { language: targetInputLayout(found.before, found.replacement) };
    }

    function learn(source, converted) {
        if (!settings.learnManual || !core.lettersKind(source) ||
            !core.lettersKind(converted) || converted.length < 4 ||
            converted.length > 32 || source.length > 32 || converted.length < 3) return;
        const word = converted.toLowerCase();
        const list = core.normalizeWords(settings.learnedWords);
        if (list.includes(word) || list.length >= 1000) return;
        settings.learnedWords = [...list, word];
        chrome.storage.local.set({ learnedWords: settings.learnedWords });
    }

    function undo(field) {
        const entry = lastChange;
        if (!entry || entry.field !== field || Date.now() - entry.when > 10000) return false;
        if (isPlainField(field)) {
            const end = entry.start + entry.after.length;
            if (field.value.slice(entry.start, end) !== entry.after ||
                field.selectionStart !== end || field.selectionEnd !== end) return false;
            setPlainText(field, entry.start, end, entry.before);
        } else {
            const info = singleNodeSelection(field);
            if (!info || !info.range.collapsed || info.node !== entry.textNode) return false;
            const end = entry.start + entry.after.length;
            if (info.node.data.slice(entry.start, end) !== entry.after ||
                info.range.startOffset !== end) return false;
            if (entry.start < 0 || !replaceInEditable(
                field, info, entry.start, end, entry.before)) return false;
        }
        lastChange = null;
        return true;
    }

    function manualLayoutStillValid(pending) {
        return pendingManualLayout === pending && Date.now() - pending.when <= 2500 &&
            fieldStillFocused(pending.field);
    }

    function attemptManualLayout(pending) {
        if (!manualLayoutStillValid(pending)) {
            if (pendingManualLayout === pending) pendingManualLayout = null;
            return;
        }
        if (pending.inFlight) return;
        if (pending.attempts >= 10) {
            pendingManualLayout = null;
            return;
        }
        pending.inFlight = true;
        pending.attempts++;
        requestInputLayout(pending.language, response => {
            pending.inFlight = false;
            if (pendingManualLayout !== pending) return;
            if (response?.status === "modifiers_held" && pending.attempts < 10 &&
                manualLayoutStillValid(pending)) {
                setTimeout(() => attemptManualLayout(pending), 150);
            } else {
                pendingManualLayout = null;
            }
        });
    }

    document.addEventListener("keyup", event => {
        const pending = pendingManualLayout;
        if (!pending || event.isTrusted === false) return;
        if (!manualLayoutStillValid(pending)) {
            pendingManualLayout = null;
            return;
        }
        if (event.key === pending.key || event.code === pending.key) pending.keyReleased = true;
        if (!pending.keyReleased || event.ctrlKey || event.altKey || event.shiftKey || event.metaKey) return;
        attemptManualLayout(pending);
    }, true);

    document.addEventListener("focusout", () => { pendingManualLayout = null; }, true);
    globalThis.addEventListener?.("blur", () => { pendingManualLayout = null; });

    document.addEventListener("keydown", event => {
        if (event.isTrusted === false) return;
        if (pendingManualLayout && !["Control", "Alt", "Shift", "Meta"].includes(event.key)) {
            pendingManualLayout = null;
        }
        if (event.defaultPrevented || event.isComposing || event.metaKey) return;
        const field = editingTarget(event);
        if (!field) return;
        const manual = event.ctrlKey && event.altKey && event.shiftKey && event.key === "F8";
        const ctrlInsert = event.ctrlKey && !event.altKey && !event.shiftKey &&
            (event.key === "Insert" || event.code === "Insert");
        const revert = !event.ctrlKey && event.altKey && event.shiftKey &&
            event.key === "Backspace";
        if (!manual && !ctrlInsert && !revert) return;
        const success = revert ? undo(field) :
            (manuallyConvert(field) || manuallyConvertBeforeCaret(field));
        if (success) {
            if (!revert && success.language) {
                pendingManualLayout = {
                    field, language: success.language,
                    key: ctrlInsert ? "Insert" : "F8", keyReleased: false, when: Date.now(),
                    attempts: 0, inFlight: false,
                };
                const pending = pendingManualLayout;
                setTimeout(() => attemptManualLayout(pending), 120);
            }
            event.preventDefault();
            event.stopPropagation();
        }
    }, true);

})();
