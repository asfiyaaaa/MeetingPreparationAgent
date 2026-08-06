/* Dashboard logic: health polling, briefing generation, export actions. */

// Resolution order: ?api= override, then config.js, then a dev fallback.
// config.js may legitimately be an empty string (same-origin, behind the nginx
// proxy), so it must be tested for type rather than truthiness — `||` would
// discard it and wrongly fall through to the dev URL.
const API_BASE_URL = (() => {
    const override = new URLSearchParams(window.location.search).get('api');
    if (override) return override.replace(/\/$/, '');
    if (typeof window.API_BASE_URL === 'string') return window.API_BASE_URL.replace(/\/$/, '');
    return 'http://127.0.0.1:8000';
})();

// Human-readable endpoint for error messages; an empty base means same-origin.
const API_LABEL = API_BASE_URL || window.location.origin;

const HEALTH_POLL_MS = 20000;

// Captions shown while a run is in flight. The backend answers in a single
// response, so these describe the pipeline — they are not progress claims.
const RUN_CAPTIONS = [
    'Sweeping today\'s calendar',
    'Expanding recurring meetings',
    'Searching mail and Teams threads',
    'Checking OneDrive for related files',
    'Filtering out unrelated results',
    'Writing the briefing',
];

document.addEventListener('DOMContentLoaded', () => {
    const el = {
        date: document.getElementById('current-date'),
        tz: document.getElementById('current-tz'),
        generate: document.getElementById('generate-btn'),
        view: document.getElementById('briefing-view'),
        window: document.getElementById('brief-window'),
        actions: document.getElementById('brief-actions'),
        copy: document.getElementById('copy-btn'),
        download: document.getElementById('download-btn'),
        print: document.getElementById('print-btn'),
        run: document.getElementById('run-status'),
        runSub: document.getElementById('run-sub'),
        runTimer: document.getElementById('run-timer'),
        conn: document.getElementById('conn'),
        connText: document.getElementById('conn-text'),
        svc: document.getElementById('svc-list'),
        toolsMini: document.getElementById('tools-mini'),
        toolChips: document.getElementById('tool-chips'),
        toolCount: document.getElementById('tool-count'),
        toasts: document.getElementById('toasts'),
    };

    let briefingMarkdown = '';
    let timers = [];

    /* ---------------------------------------------------------------- date */

    const now = new Date();
    el.date.textContent = now.toLocaleDateString(undefined, {
        weekday: 'long', year: 'numeric', month: 'long', day: 'numeric',
    });
    el.tz.textContent = Intl.DateTimeFormat().resolvedOptions().timeZone || '';

    /* -------------------------------------------------------------- toasts */

    function toast(message, kind = 'info') {
        const icons = { ok: 'fa-circle-check', bad: 'fa-circle-exclamation', info: 'fa-circle-info' };
        const node = document.createElement('div');
        node.className = `toast ${kind}`;
        node.innerHTML = `<i class="fa-solid ${icons[kind]}"></i><span></span>`;
        node.querySelector('span').textContent = message;
        el.toasts.appendChild(node);

        setTimeout(() => {
            node.classList.add('out');
            node.addEventListener('animationend', () => node.remove(), { once: true });
        }, 4200);
    }

    /* -------------------------------------------------------------- health */

    function setService(name, up) {
        const li = el.svc.querySelector(`[data-svc="${name}"]`);
        if (!li) return;
        li.classList.toggle('up', up);
        li.classList.toggle('down', !up);
    }

    function renderTools(tools) {
        if (!tools || !tools.length) {
            el.toolsMini.hidden = true;
            return;
        }
        el.toolsMini.hidden = false;
        el.toolCount.textContent = tools.length;
        el.toolChips.innerHTML = '';
        tools.forEach(name => {
            const chip = document.createElement('span');
            chip.className = 'tool-chip';
            chip.textContent = name;
            el.toolChips.appendChild(chip);
        });
    }

    async function checkHealth() {
        try {
            const res = await fetch(`${API_BASE_URL}/api/health`);
            const data = await res.json();

            // Reaching the endpoint at all proves the backend is up, even when
            // it reports the MCP server behind it as unreachable.
            setService('backend', true);
            setService('mcp', Boolean(data.mcp_connected));
            renderTools(data.tools);

            if (data.mcp_connected) {
                el.conn.dataset.state = 'ok';
                el.connText.textContent = 'All services connected';
            } else {
                el.conn.dataset.state = 'down';
                el.connText.textContent = 'MCP server unreachable';
            }
        } catch {
            setService('backend', false);
            setService('mcp', false);
            renderTools([]);
            el.conn.dataset.state = 'down';
            el.connText.textContent = 'Backend unreachable';
        }
    }

    checkHealth();
    setInterval(checkHealth, HEALTH_POLL_MS);

    /* --------------------------------------------------------- run status */

    function startRun() {
        const started = Date.now();
        el.run.classList.remove('hidden');
        el.runTimer.textContent = '0s';
        el.runSub.textContent = RUN_CAPTIONS[0];

        timers.push(setInterval(() => {
            el.runTimer.textContent = `${Math.round((Date.now() - started) / 1000)}s`;
        }, 1000));

        let i = 0;
        timers.push(setInterval(() => {
            i = (i + 1) % RUN_CAPTIONS.length;
            el.runSub.textContent = RUN_CAPTIONS[i];
        }, 4500));
    }

    function stopRun() {
        timers.forEach(clearInterval);
        timers = [];
        el.run.classList.add('hidden');
    }

    /* ---------------------------------------------------------- rendering */

    function showState({ icon, iconClass = '', title, body, hint, retry }) {
        el.view.innerHTML = '';

        const wrap = document.createElement('div');
        wrap.className = 'state';
        wrap.innerHTML = `
            <div class="state-ico ${iconClass}"><i class="fa-solid ${icon}"></i></div>
            <h3></h3>
            <p></p>
        `;
        wrap.querySelector('h3').textContent = title;
        wrap.querySelector('p').textContent = body;

        if (hint) {
            const pre = document.createElement('div');
            pre.className = 'state-hint';
            pre.textContent = hint;
            wrap.appendChild(pre);
        }

        if (retry) {
            const btn = document.createElement('button');
            btn.className = 'btn btn-ghost';
            btn.innerHTML = '<i class="fa-solid fa-rotate-right"></i> Try again';
            btn.addEventListener('click', generate);
            wrap.appendChild(btn);
        }

        el.view.appendChild(wrap);
    }

    function renderMarkdown(markdown) {
        const article = document.createElement('article');
        article.className = 'md';
        article.innerHTML = marked.parse(markdown);

        // Anything the model links to is external; never let it navigate this tab.
        article.querySelectorAll('a[href]').forEach(a => {
            a.target = '_blank';
            a.rel = 'noopener noreferrer';
        });

        el.view.innerHTML = '';
        el.view.appendChild(article);
    }

    /* ----------------------------------------------------------- generate */

    async function generate() {
        el.generate.disabled = true;
        el.actions.hidden = true;
        el.window.textContent = '';
        briefingMarkdown = '';

        startRun();
        showState({
            icon: 'fa-wand-magic-sparkles',
            iconClass: 'spin',
            title: 'Compiling your briefing',
            body: 'The agent is querying your calendar, mail, Teams and OneDrive. This usually takes 20–40 seconds.',
        });

        try {
            const res = await fetch(`${API_BASE_URL}/api/briefing`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
            });

            const data = await res.json().catch(() => ({}));

            if (!res.ok) {
                throw new Error(data.error || `Request failed with status ${res.status}`);
            }

            briefingMarkdown = data.briefing || '';
            renderMarkdown(briefingMarkdown);

            el.window.textContent = data.target_window ? `Window: ${data.target_window}` : '';
            el.actions.hidden = false;

            if (data.reminders_dispatched) {
                toast('Briefing ready. Organizer reminders are being sent.', 'ok');
            } else {
                toast('Briefing ready.', 'ok');
            }
        } catch (error) {
            const offline = error instanceof TypeError;
            showState({
                icon: offline ? 'fa-plug-circle-xmark' : 'fa-triangle-exclamation',
                iconClass: 'bad',
                title: offline ? 'Cannot reach the backend' : 'Generation failed',
                body: offline
                    ? `Nothing is answering at ${API_LABEL}. Start the services, then try again.`
                    : error.message,
                hint: offline ? 'python -m mcp_server.server\npython -m backend.app' : null,
                retry: true,
            });
            toast(offline ? 'Backend unreachable' : 'Briefing failed', 'bad');
            checkHealth();
        } finally {
            stopRun();
            el.generate.disabled = false;
        }
    }

    el.generate.addEventListener('click', generate);

    /* ------------------------------------------------------------ actions */

    function flash(button) {
        const icon = button.querySelector('i');
        const original = icon.className;
        icon.className = 'fa-solid fa-check';
        button.classList.add('done');
        setTimeout(() => {
            icon.className = original;
            button.classList.remove('done');
        }, 1600);
    }

    el.copy.addEventListener('click', async () => {
        if (!briefingMarkdown) return;
        try {
            await navigator.clipboard.writeText(briefingMarkdown);
            flash(el.copy);
            toast('Markdown copied to clipboard', 'ok');
        } catch {
            toast('Clipboard blocked by the browser', 'bad');
        }
    });

    el.download.addEventListener('click', () => {
        if (!briefingMarkdown) return;
        const stamp = new Date().toISOString().slice(0, 10);
        const blob = new Blob([briefingMarkdown], { type: 'text/markdown;charset=utf-8' });
        const url = URL.createObjectURL(blob);

        const link = document.createElement('a');
        link.href = url;
        link.download = `meeting-briefing-${stamp}.md`;
        link.click();

        URL.revokeObjectURL(url);
        flash(el.download);
        toast('Briefing downloaded', 'ok');
    });

    el.print.addEventListener('click', () => window.print());

    /* ---------------------------------------------------------- shortcuts */

    document.addEventListener('keydown', (e) => {
        const typing = /^(INPUT|TEXTAREA)$/.test(document.activeElement?.tagName);
        if (typing) return;

        // Ctrl/Cmd+Enter runs a briefing; plain "g" is a quick shortcut.
        if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
            e.preventDefault();
            if (!el.generate.disabled) generate();
        } else if (e.key === 'g' && !e.ctrlKey && !e.metaKey && !e.altKey) {
            if (!el.generate.disabled) generate();
        }
    });
});
