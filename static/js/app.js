(function () {
    "use strict";
    const $ = (s, el = document) => el.querySelector(s);
    const $$ = (s, el = document) => Array.from(el.querySelectorAll(s));

    /* ---- Theme toggle ---- */
    $$("[data-theme-toggle]").forEach((btn) => btn.addEventListener("click", () => {
        const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
        document.documentElement.setAttribute("data-theme", next);
        localStorage.setItem("colorMode", next);
    }));

    /* ---- Generic body-class toggles (mobile nav, sidebar, lesson outline) ---- */
    $$("[data-toggle-class]").forEach((el) => el.addEventListener("click", () => {
        document.body.classList.toggle(el.dataset.toggleClass);
    }));

    /* ---- Sticky header shadow ---- */
    const header = $("#siteHeader");
    if (header) {
        const onScroll = () => header.classList.toggle("scrolled", window.scrollY > 8);
        window.addEventListener("scroll", onScroll, { passive: true });
        onScroll();
    }

    /* ---- Dropdowns ---- */
    document.addEventListener("click", (e) => {
        const trigger = e.target.closest("[data-dropdown]");
        $$(".dropdown.open").forEach((d) => { if (!trigger || d !== trigger.parentElement) d.classList.remove("open"); });
        if (trigger) { e.preventDefault(); trigger.parentElement.classList.toggle("open"); }
    });

    /* ---- Toasts ---- */
    const dismiss = (t) => { t.classList.add("hide"); setTimeout(() => t.remove(), 300); };
    $$(".toast").forEach((t, i) => {
        $(".toast-close", t).addEventListener("click", () => dismiss(t));
        // keep messages that contain credentials visible until closed
        if (!t.classList.contains("sticky") && !/password|token/i.test(t.textContent)) setTimeout(() => dismiss(t), 5000 + i * 400);
    });
    window.toast = (msg, type = "success") => {
        const box = $("#toasts");
        const t = document.createElement("div");
        t.className = `toast toast-${type}`;
        t.innerHTML = `<span class="toast-msg"></span><button class="toast-close" type="button" aria-label="Dismiss">✕</button>`;
        $(".toast-msg", t).textContent = msg;
        $(".toast-close", t).addEventListener("click", () => dismiss(t));
        box.appendChild(t);
        setTimeout(() => dismiss(t), 3000);
    };

    /* ---- Confirm modal for destructive forms ---- */
    const modal = $("#confirmModal");
    let pending = null;
    const closeModal = () => { modal.hidden = true; pending = null; };
    document.addEventListener("submit", (e) => {
        const form = e.target;
        if (!form.matches("form[data-confirm]") || form.dataset.confirmed) return;
        e.preventDefault();
        pending = { form, submitter: e.submitter };
        $("#confirmText").textContent = form.dataset.confirm;
        const isDelete = /delete|remove|leave/i.test(form.dataset.confirm);
        $("#confirmOk").textContent = isDelete ? "Yes, continue" : "Confirm";
        modal.hidden = false;
        $("#confirmOk").focus();
    });
    if (modal) {
        $("#confirmCancel").addEventListener("click", closeModal);
        modal.addEventListener("click", (e) => { if (e.target === modal) closeModal(); });
        $("#confirmOk").addEventListener("click", () => {
            if (!pending) return;
            pending.form.dataset.confirmed = "1";
            if (pending.form.requestSubmit) pending.form.requestSubmit(pending.submitter || undefined);
            else pending.form.submit();
        });
        document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !modal.hidden) closeModal(); });
    }

    /* ---- Auto-submit filter forms ---- */
    $$("form[data-autosubmit]").forEach((form) => {
        let timer;
        $$("select", form).forEach((s) => s.addEventListener("change", () => form.submit()));
        $$("input[type=search]", form).forEach((inp) => {
            inp.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(() => form.submit(), 450); });
            if (inp.value && document.activeElement === document.body) {
                inp.focus(); inp.setSelectionRange(inp.value.length, inp.value.length);
            }
        });
    });

    /* ---- Admin global search scope ---- */
    const scope = $("#searchScope"), gForm = $("#globalSearchForm");
    if (scope && gForm) {
        const setScope = () => {
            gForm.action = scope.value;
            $("#globalSearch").placeholder = `Search ${scope.options[scope.selectedIndex].text.toLowerCase()}…`;
        };
        scope.addEventListener("change", setScope);
        const path = location.pathname;
        $$("option", scope).forEach((o) => { if (path.startsWith(o.value)) scope.value = o.value; });
        setScope();
    }
    document.addEventListener("keydown", (e) => {
        if (e.key !== "/" || /INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName)) return;
        const s = $("#globalSearch") || $(".hero-search input") || $(".search-box input");
        if (s) { e.preventDefault(); s.focus(); }
    });

    /* ---- Inline enrollment editing ---- */
    $$("[data-autosave]").forEach((sel) => sel.addEventListener("change", () => {
        const form = document.getElementById(sel.getAttribute("form"));
        if (sel.name === "status" && sel.value === "Completed") {
            const p = document.querySelector(`input[name=progress][form="${form.id}"]`);
            if (p) p.value = 100;
        }
        form.submit();
    }));
    $$(".num-input, .grade-input").forEach((inp) => {
        inp.addEventListener("input", () => {
            const row = inp.closest("tr");
            if (row) row.classList.add("dirty");
            if (inp.classList.contains("num-input") && row) {
                const bar = $(".progress span", row);
                const v = Math.max(0, Math.min(100, parseInt(inp.value || 0, 10)));
                if (bar) { bar.style.width = v + "%"; bar.className = v >= 100 ? "done" : v >= 60 ? "good" : ""; }
            }
        });
        inp.addEventListener("keydown", (e) => {
            if (e.key === "Enter") { e.preventDefault(); document.getElementById(inp.getAttribute("form")).submit(); }
        });
    });

    /* ---- Bulk selection ---- */
    const selectAll = $("#selectAll"), bulkBar = $("#bulkBar");
    if (selectAll && bulkBar) {
        const checks = $$(".row-check");
        const update = () => {
            const n = checks.filter((c) => c.checked).length;
            bulkBar.hidden = n === 0;
            $("#bulkCount").textContent = n;
            selectAll.checked = n > 0 && n === checks.length;
            selectAll.indeterminate = n > 0 && n < checks.length;
        };
        selectAll.addEventListener("change", () => { checks.forEach((c) => (c.checked = selectAll.checked)); update(); });
        checks.forEach((c) => c.addEventListener("change", update));
    }

    /* ---- Module title rename on blur ---- */
    $$(".module-title-form .ghost-input").forEach((inp) => {
        const original = inp.value;
        inp.addEventListener("blur", () => { if (inp.value.trim() && inp.value !== original) inp.form.submit(); });
    });

    /* ---- Password show/hide & strength meter ---- */
    $$(".pw-toggle").forEach((btn) => btn.addEventListener("click", () => {
        const inp = btn.parentElement.querySelector("input");
        const show = inp.type === "password";
        inp.type = show ? "text" : "password";
        btn.textContent = show ? "Hide" : "Show";
    }));
    const pw = $("#pw"), meter = $("#pwMeter span");
    if (pw && meter) pw.addEventListener("input", () => {
        const v = pw.value;
        let score = 0;
        if (v.length >= 6) score++;
        if (v.length >= 10) score++;
        if (/[A-Z]/.test(v) && /[a-z]/.test(v)) score++;
        if (/\d/.test(v)) score++;
        if (/[^A-Za-z0-9]/.test(v)) score++;
        meter.style.width = (score / 5 * 100) + "%";
        meter.style.background = ["#ef4444", "#ef4444", "#f59e0b", "#eab308", "#22c55e", "#16a34a"][score];
    });

    /* ---- Character counters ---- */
    $$("textarea[data-counter]").forEach((ta) => {
        const out = ta.parentElement.querySelector(".counter");
        const update = () => { out.textContent = `${ta.value.length} / ${ta.maxLength}`; };
        ta.addEventListener("input", update);
        update();
    });

    /* ---- File dropzone ---- */
    const dz = $("#dropzone"), fileInput = $("#fileInput");
    if (dz && fileInput) {
        fileInput.addEventListener("change", () => { $("#fileName").textContent = fileInput.files[0] ? fileInput.files[0].name : "Choose a CSV file"; });
        ["dragenter", "dragover"].forEach((ev) => dz.addEventListener(ev, () => dz.classList.add("drag")));
        ["dragleave", "drop"].forEach((ev) => dz.addEventListener(ev, () => dz.classList.remove("drag")));
    }

    /* ---- Copy to clipboard ---- */
    $$("[data-copy]").forEach((btn) => btn.addEventListener("click", async () => {
        try { await navigator.clipboard.writeText(btn.dataset.copy); window.toast("Link copied to clipboard"); }
        catch { window.prompt("Copy this link:", btn.dataset.copy); }
    }));

    /* ---- Animated counters ---- */
    $$("[data-count]").forEach((el) => {
        const target = parseInt(el.dataset.count, 10) || 0;
        if (target < 2) return;
        const start = performance.now(), dur = 900;
        const tick = (now) => {
            const p = Math.min(1, (now - start) / dur);
            el.textContent = Math.round(target * (1 - Math.pow(1 - p, 3)));
            if (p < 1) requestAnimationFrame(tick);
        };
        requestAnimationFrame(tick);
    });

    /* ---- Notes autosave ---- */
    $$("form[data-autosave]").forEach((form) => {
        const area = $("textarea", form), state = $("[data-save-state]", form);
        let timer, last = area.value;
        const save = async () => {
            if (area.value === last) return;
            state.textContent = "Saving…";
            try {
                const res = await fetch(form.action, { method: "POST", body: new FormData(form),
                    headers: { "X-Requested-With": "fetch" }, credentials: "same-origin" });
                if (!res.ok) throw new Error(res.status);
                last = area.value;
                state.textContent = "Saved just now";
            } catch (err) { state.textContent = "Couldn't save. Use the button"; }
        };
        area.addEventListener("input", () => { state.textContent = "Unsaved changes"; clearTimeout(timer); timer = setTimeout(save, 1200); });
        area.addEventListener("blur", save);
    });

    /* ---- Quiz: answered counter + leave warning ---- */
    const quiz = $("#quizForm");
    if (quiz) {
        const label = $("[data-quiz-progress]", quiz), total = $$(".quiz-q", quiz).length;
        quiz.addEventListener("change", () => {
            const names = new Set($$("input[type=radio]:checked", quiz).map((i) => i.name));
            label.textContent = `${names.size} of ${total} answered`;
        });
        let submitting = false;
        quiz.addEventListener("submit", () => { submitting = true; });
        window.addEventListener("beforeunload", (e) => {
            if (!submitting && $$("input[type=radio]:checked", quiz).length) { e.preventDefault(); e.returnValue = ""; }
        });
    }

    /* ---- Attendance: mark all ---- */
    $$("[data-mark-all]").forEach((btn) => btn.addEventListener("click", () => {
        $$(`input[type=radio][value="${btn.dataset.markAll}"]`, btn.closest("form")).forEach((r) => { r.checked = true; });
    }));

    /* ---- Confirm-before-submit buttons ---- */
    $$("[data-confirm-submit]").forEach((btn) => btn.closest("form").setAttribute("data-confirm", btn.dataset.confirmSubmit));

    /* ---- Settings: live theme preview ---- */
    $$(".theme-opt input").forEach((inp) => inp.addEventListener("change", () => {
        const cs = getComputedStyle(inp.closest(".theme-opt"));
        document.documentElement.style.setProperty("--brand", cs.getPropertyValue("--sw").trim());
        document.documentElement.style.setProperty("--brand-2", cs.getPropertyValue("--sw2").trim());
    }));

    /* ---- Drag & drop file fields ---- */
    $$("[data-dropzone]").forEach((zone) => {
        const input = $("input[type=file]", zone), label = $("[data-dz-name]", zone);
        const show = () => {
            const f = input.files[0];
            label.textContent = f ? `${f.name} · ${(f.size / 1048576).toFixed(1)} MB` : "";
            zone.classList.toggle("has-file", !!f);
        };
        input.addEventListener("change", show);
        ["dragenter", "dragover"].forEach((ev) => zone.addEventListener(ev, (e) => { e.preventDefault(); zone.classList.add("drag"); }));
        ["dragleave", "drop"].forEach((ev) => zone.addEventListener(ev, () => zone.classList.remove("drag")));
        zone.addEventListener("drop", (e) => {
            e.preventDefault();
            if (e.dataTransfer.files.length) { input.files = e.dataTransfer.files; show(); }
        });
    });

    /* ---- Quick upload buttons submit as soon as a file is picked ---- */
    $$("[data-autosubmit-file]").forEach((inp) => inp.addEventListener("change", () => {
        if (inp.files.length) inp.form.requestSubmit ? inp.form.requestSubmit() : inp.form.submit();
    }));

    /* ---- Upload progress for forms with files (large videos) ---- */
    $$("form[data-upload-progress]").forEach((form) => form.addEventListener("submit", (e) => {
        const files = $$("input[type=file]", form).reduce((n, i) => n + i.files.length, 0);
        if (!files || !window.FormData || e.defaultPrevented) return;
        e.preventDefault();
        const overlay = document.createElement("div");
        overlay.className = "upload-overlay";
        overlay.innerHTML = '<div class="upload-card"><strong>Uploading…</strong><div class="upload-bar"><span></span></div><small>0%</small><p class="muted small">Please keep this page open.</p></div>';
        document.body.appendChild(overlay);
        const bar = $(".upload-bar span", overlay), pct = $("small", overlay);
        const xhr = new XMLHttpRequest();
        xhr.open("POST", form.action || location.href);
        xhr.upload.addEventListener("progress", (ev) => {
            if (!ev.lengthComputable) return;
            const p = Math.round((ev.loaded / ev.total) * 100);
            bar.style.width = p + "%";
            pct.textContent = p < 100 ? `${p}% · ${(ev.loaded / 1048576).toFixed(1)} of ${(ev.total / 1048576).toFixed(1)} MB` : "Processing…";
        });
        xhr.addEventListener("load", () => {
            if (xhr.status === 413) { overlay.remove(); window.toast("File too large: videos up to 500 MB, other files 20 MB.", "error"); return; }
            window.location.href = xhr.responseURL || location.href;
        });
        xhr.addEventListener("error", () => { overlay.remove(); window.toast("Upload failed. Check your connection and try again.", "error"); });
        xhr.send(new FormData(form, e.submitter));
    }));

    /* ---- Lesson video: speed control + resume where you left off ---- */
    $$("video[data-lesson-video]").forEach((video) => {
        const key = "video-pos-" + video.dataset.lessonVideo;
        const speed = $("[data-video-speed]");
        const savedRate = parseFloat(localStorage.getItem("video-rate") || "1");
        video.addEventListener("loadedmetadata", () => {
            const pos = parseFloat(localStorage.getItem(key) || "0");
            if (pos > 5 && pos < video.duration - 10) video.currentTime = pos;
            video.playbackRate = savedRate;
            if (speed) speed.value = String(savedRate);
        });
        let last = 0;
        video.addEventListener("timeupdate", () => {
            if (Math.abs(video.currentTime - last) > 4) { last = video.currentTime; localStorage.setItem(key, String(last)); }
        });
        video.addEventListener("ended", () => localStorage.removeItem(key));
        if (speed) speed.addEventListener("change", () => {
            video.playbackRate = parseFloat(speed.value);
            localStorage.setItem("video-rate", speed.value);
        });
    });
})();
