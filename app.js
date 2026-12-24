'use strict';

(() => {
  const DEFAULT_POLL_MS = 15000;
  const FETCH_TIMEOUT_MS = 8000;

  const STATE_CLASSES = Object.freeze({
    active: 'tag tag-ok',
    running: 'tag tag-ok',
    activating: 'tag tag-warn',
    deactivating: 'tag tag-warn',
    restarting: 'tag tag-warn',
    paused: 'tag tag-warn',
    failed: 'tag tag-danger',
    dead: 'tag tag-danger',
    exited: 'tag tag-muted',
    inactive: 'tag tag-muted',
    unavailable: 'tag tag-muted',
    created: 'tag tag-muted',
  });

  const el = (id) => document.getElementById(id);

  const formatGiB = (bytes) => {
    if (typeof bytes !== 'number' || !Number.isFinite(bytes)) {
      return 'N/A';
    }
    return (bytes / 1024 ** 3).toFixed(1) + ' GiB';
  };

  function createStateTag(rawState) {
    const label = String(rawState || 'unknown');
    const normalized = label.trim().toLowerCase();
    const span = document.createElement('span');
    span.className = Object.hasOwn(STATE_CLASSES, normalized)
      ? STATE_CLASSES[normalized]
      : 'tag tag-muted';
    span.textContent = label;
    return span;
  }

  function renderTable(targetId, captionText, headers, rows, stateColumnIndex) {
    const box = el(targetId);
    if (!box) {
      return;
    }
    box.replaceChildren();
    if (!Array.isArray(rows) || rows.length === 0) {
      const empty = document.createElement('p');
      empty.className = 'muted';
      empty.textContent = 'No items configured or found.';
      box.append(empty);
      return;
    }

    const table = document.createElement('table');
    const caption = document.createElement('caption');
    caption.className = 'sr-only';
    caption.textContent = captionText;
    table.append(caption);

    const headRow = table.createTHead().insertRow();
    headers.forEach((header) => {
      const th = document.createElement('th');
      th.scope = 'col';
      th.textContent = header;
      headRow.append(th);
    });

    const body = table.createTBody();
    rows.forEach((row) => {
      const tr = body.insertRow();
      row.forEach((value, idx) => {
        const td = tr.insertCell();
        if (idx === stateColumnIndex) {
          td.append(createStateTag(value));
        } else {
          td.textContent = String(value ?? '');
        }
      });
    });

    box.append(table);
  }

  let pending = false;
  let pollMs = DEFAULT_POLL_MS;
  let timerId = null;

  function scheduleNext() {
    if (timerId !== null) {
      window.clearTimeout(timerId);
    }
    timerId = window.setTimeout(refresh, pollMs);
  }

  async function refresh() {
    if (pending) {
      return;
    }
    pending = true;
    const refreshButton = el('refresh');
    const main = el('main-content');
    if (refreshButton) {
      refreshButton.disabled = true;
    }
    if (main) {
      main.setAttribute('aria-busy', 'true');
    }

    const controller = new AbortController();
    const timeoutId = window.setTimeout(() => controller.abort(), FETCH_TIMEOUT_MS);

    try {
      const response = await fetch('/api/health', {
        method: 'GET',
        cache: 'no-store',
        signal: controller.signal,
      });

      let data = null;
      try {
        data = await response.json();
      } catch {
        throw new Error(`Invalid JSON response (HTTP ${response.status})`);
      }

      if (!response.ok || !data || typeof data !== 'object' || data.error) {
        throw new Error((data && data.error) || `Collector unavailable (HTTP ${response.status})`);
      }

      if (typeof data.interval_seconds === 'number' && data.interval_seconds >= 5) {
        pollMs = data.interval_seconds * 1000;
      }

      el('error').classList.add('hidden');
      el('mode').textContent = data.demo
        ? 'DEMO MODE · illustrative metrics'
        : `LIVE · localhost only · updates every ${Math.round(pollMs / 1000)} seconds`;

      if (data.memory && typeof data.memory.percent === 'number') {
        el('mem').textContent = `${data.memory.percent}%`;
        el('mem-bar').value = data.memory.percent;
        el('mem-detail').textContent =
          `${formatGiB(data.memory.used)} of ${formatGiB(data.memory.total)}`;
      } else {
        el('mem').textContent = 'N/A';
        el('mem-bar').value = 0;
        el('mem-detail').textContent = 'Linux /proc data unavailable';
      }

      if (data.disk && typeof data.disk.percent === 'number') {
        el('disk').textContent = `${data.disk.percent}%`;
        el('disk-bar').value = data.disk.percent;
        el('disk-detail').textContent =
          `${formatGiB(data.disk.used)} of ${formatGiB(data.disk.total)} · ${data.disk.path || '/'}`;
      } else {
        el('disk').textContent = 'N/A';
        el('disk-bar').value = 0;
        el('disk-detail').textContent = 'Disk metrics unavailable';
      }

      if (typeof data.uptime_seconds === 'number' && Number.isFinite(data.uptime_seconds)) {
        const days = Math.floor(data.uptime_seconds / 86400);
        const hours = Math.floor((data.uptime_seconds % 86400) / 3600);
        el('uptime').textContent = `${days}d ${hours}h`;
      } else {
        el('uptime').textContent = 'N/A';
      }

      if (Array.isArray(data.load) && data.load.length > 0) {
        const formattedLoad = data.load
          .map((n) => (typeof n === 'number' ? n.toFixed(2) : 'N/A'))
          .join(' / ');
        const cpus = typeof data.cpu_count === 'number' ? data.cpu_count : '?';
        el('load').textContent = `${formattedLoad} · ${cpus} CPUs`;
      } else {
        el('load').textContent = 'Load unavailable';
      }

      const services = Array.isArray(data.services) ? data.services : [];
      renderTable(
        'services',
        'Configured systemd service statuses',
        ['Service', 'State'],
        services.map((s) => [s.name, s.state]),
        1,
      );

      const containers = data.containers || { available: false, items: [] };
      if (!containers.available) {
        const containerBox = el('containers');
        containerBox.replaceChildren();
        const note = document.createElement('p');
        note.className = 'muted';
        note.textContent = containers.note || 'Docker unavailable';
        containerBox.append(note);
      } else {
        const items = Array.isArray(containers.items) ? containers.items : [];
        renderTable(
          'containers',
          'Docker container inventory',
          ['Container', 'Image', 'State', 'Status'],
          items.map((c) => [c.name, c.image, c.state, c.status]),
          2,
        );
      }

      const captured = data.captured_at ? new Date(data.captured_at).toLocaleString() : 'unknown';
      el('updated').textContent = `Captured ${captured}`;
    } catch (error) {
      const message = error && error.name === 'AbortError'
        ? 'Request timed out'
        : (error && error.message) || 'Collector request failed';
      el('error').textContent = `${message} — displayed metrics may be stale.`;
      el('error').classList.remove('hidden');
    } finally {
      window.clearTimeout(timeoutId);
      pending = false;
      if (refreshButton) {
        refreshButton.disabled = false;
      }
      if (main) {
        main.removeAttribute('aria-busy');
      }
      scheduleNext();
    }
  }

  const refreshBtn = el('refresh');
  if (refreshBtn) {
    refreshBtn.addEventListener('click', refresh);
  }
  refresh();
})();
