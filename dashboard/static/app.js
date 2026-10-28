Warning: truncated output (original token count: 50075)
Total output lines: 2205

/* GitHub 状态看板 — 单页渲染逻辑（无构建、无依赖）。
 * 数据来自同站点静态 snapshot.json；每个区块独立渲染，区块级错误只影响自己的卡片。
 * Modified by PPMA (#1468): see dashboard/NOTICE and UPSTREAM.md for the change. */
(() => {
  'use strict';

  // ------------------------------------------------------------ utilities
  const $ = (sel, root = document) => root.querySelector(sel);
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const n = (v) => (v == null ? '—' : Number(v).toLocaleString('zh-CN'));
  const pct = (v) => (v == null ? '—' : `${Number(v).toFixed(1)}%`);
  const dur = (s) => {
    if (s == null) return '—';
    s = Math.round(s);
    if (s < 60) return `${s}s`;
    if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`;
    return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
  };
  const hours = (h) => (h == null ? '—' : h * 60 < 1 ? '<1 分钟' : h < 1 ? `${Math.round(h * 60)} 分钟` : h < 48 ? `${h.toFixed(1)} 小时` : `${(h / 24).toFixed(1)} 天`);
  const codeify = (s) => esc(s).replace(/`([^`]+)`/g, '<code>$1</code>');
  // Memory-only parts of the snapshot come back from the disk cache as {redacted:true} after a restart.
  const live = (v) => (v && typeof v === 'object' && v.redacted ? null : v);
  const pending = (v) => !!(v && typeof v === 'object' && v.redacted);
  const memoryOnlyNote = (what) => `<div class="muted">${badge('内存态', 'info')} ${esc(what)}只保留在进程内存、不写入磁盘缓存；服务刚重启，等待本轮采集（约 15 秒）后显示。</div>`;
  const ago = (iso) => {
    if (!iso) return '—';
    const diff = (Date.now() - new Date(iso).getTime()) / 1000;
    if (diff < 60) return '刚刚';
    if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`;
    if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`;
    if (diff < 86400 * 60) return `${Math.floor(diff / 86400)} 天前`;
    return `${Math.floor(diff / 86400 / 30)} 个月前`;
  };
  const date = (iso) => (iso ? new Date(iso).toLocaleString('zh-CN', { hour12: false }) : '—');
  const shortDate = (iso) => {
    const d = new Date(iso);
    return Number.isNaN(d.getTime()) ? '—' : `${d.getMonth() + 1}/${d.getDate()}`;
  };
  const shortDateTime = (iso) => {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return '—';
    return `${shortDate(iso)} ${[d.getHours(), d.getMinutes(), d.getSeconds()].map((value) => String(value).padStart(2, '0')).join(':')}`;
  };
  const days = (d) => (d == null ? '—' : d < 1 ? '<1 天' : `${Math.round(d)} 天`);
  const tip = (text) => ` data-tip="${esc(text)}"`;
  const link = (href, text, extra = '') => `<a href="${esc(/^https:\/\//.test(href || "") ? href : "#")}" target="_blank" rel="noopener"${extra}>${text}</a>`;
  const LAYER_COLOR = { unit: 'var(--s1)', e2e: 'var(--s2)', st: 'var(--s3)', 'ci-self': 'var(--s4)', tooling: 'var(--s5)', other: 'var(--muted)' };
  const LAYER_NAME = { unit: '单元 (unit)', e2e: '端到端 (e2e)', st: '系统/冒烟 (st)', 'ci-self': 'CI 自检', tooling: '脚本工具', other: '其他' };
  const CONCLUSION_TONE = { success: 'good', failure: 'bad', timed_out: 'bad', cancelled: '', skipped: '', in_progress: 'warn', queued: 'warn', pending: 'warn', neutral: '', action_required: 'warn', startup_failure: 'bad', error: 'bad', expected: 'warn' };
  const CONCLUSION_NAME = { success: '成功', failure: '失败', timed_out: '超时', cancelled: '取消', skipped: '跳过', in_progress: '运行中', queued: '排队', pending: '等待', neutral: '中性', action_required: '需处理', startup_failure: '启动失败', error: '错误', expected: '等待' };

  const VIEW_KEY = 'gsb.list.view', LINE_KEY = 'gsb.line', COV_SORT_KEY = 'gsb.coverage.sort';
  const loadViews = () => { try { return { issues: 'table', prs: 'table', ...JSON.parse(localStorage.getItem(VIEW_KEY) || '{}') }; } catch (e) { return { issues: 'table', prs: 'table' }; } };
  const loadLine = () => { try { return localStorage.getItem(LINE_KEY); } catch (e) { return null; } };
  const loadCovSort = () => { try { return localStorage.getItem(COV_SORT_KEY) === 'lines' ? 'lines' : 'name'; } catch (e) { return 'name'; } };
  const STATE = { snap: null, status: null, tab: 'overview', views: loadViews(), line: loadLine(), covOpen: new Set(), covSort: loadCovSort(), sort: {}, filters: { issueQ: '', issueLabel: '', issueAssignee: '', runBranch: '' }, ageFilter: { issues: null, prs: null }, coverageWeekOffset: 0, e2e: null, e2eSteps: {}, e2eFilter: { status: '', q: '' }, e2eLoading: new Set(), e2eErrors: new Set(), e2eCollapsed: new Set(), pollTimer: null };
  const returnParams = new URLSearchParams(location.search);
  const returnFocus = { line: returnParams.get('returnLine'), caseName: returnParams.get('returnCase'), pending: !!returnParams.get('returnCase'),
    e2eKey: returnParams.get('returnE2E'), e2ePending: !!returnParams.get('returnE2E') };

  // ------------------------------------------------------------ components
  const badge = (text, tone = '', extra = '') => `<span class="badge ${tone}"${extra}>${esc(text)}</span>`;
  const conclusionBadge = (c) => badge(CONCLUSION_NAME[c] || c || '未知', CONCLUSION_TONE[c] ?? '');
  const tiles = (items) => `<div class="tiles">${items.map((t) => {
    const inner = `<div class="label"><span>${esc(t.label)}</span>${t.tag ? `<span>${t.tag}</span>` : ''}</div>
      <div class="value">${t.value}${t.unit ? `<small>${esc(t.unit)}</small>` : ''}</div>${t.sub ? `<div class="foot">${t.sub}</div>` : ''}`;
    return `<div class="tile ${t.tone || ''}">${t.href ? `<a href="${esc(t.href)}">${inner}</a>` : inner}</div>`;
  }).join('')}</div>`;
  const card = (title, body, opts = {}) => `<div class="card ${opts.span2 ? 'span2' : ''}"><h3>${esc(title)}${opts.sub ? `<span class="sub">${opts.sub}</span>` : ''}</h3>${body}</div>`;
  const empty = (text) => `<div class="empty">${esc(text)}</div>`;
  const kv = (pairs) => `<dl class="kv">${pairs.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${v}</dd>`).join('')}</dl>`;
  const sectionHead = (title, sub = '') => `<div class="section-head"><h2>${esc(title)}</h2><span class="sub">${sub}</span></div>`;

  /** Horizontal magnitude bars: one hue (sequential job), value text in ink. */
  const bars = (items, opts = {}) => {
    if (!items.length) return empty(opts.emptyText || '暂无数据');
    const max = opts.max ?? Math.max(...items.map((i) => i.value || 0), 1);
    return `<div class="bars">${items.map((i) => {
      const segs = i.segments
        ? i.segments.map((s) => `<span class="fill" style="width:${(s.value / max) * 100}%;background:${s.color}"${tip(`${s.name}: ${s.value}`)}></span>`).join('')
        : `<span class="fill" style="width:${((i.value || 0) / max) * 100}%;${i.color ? `background:${i.color}` : ''}"></span>`;
      return `<span class="lbl" title="${esc(i.label)}">${i.labelHtml || esc(i.label)}</span><span class="track">${segs}</span><span class="val">${i.valueText ?? n(i.value)}</span>`;
    }).join('')}</div>`;
  };
  const legend = (items) => `<div class="legend">${items.map((i) => `<span><i style="background:${i.color}"></i>${esc(i.name)}${i.value != null ? ` ${n(i.value)}` : ''}</span>`).join('')}</div>`;
  const stack = (segments) => {
    const total = segments.reduce((a, s) => a + (s.value || 0), 0) || 1;
    return `<div class="stack">${segments.filter((s) => s.value).map((s) => `<span style="width:${(s.value / total) * 100}%;background:${s.color}"${tip(`${s.name}: ${s.value} (${((s.value / total) * 100).toFixed(1)}%)`)}></span>`).join('')}</div>`;
  };
  const ratioBar = (v, tone = '') => `<span class="ratio ${tone}"><span style="width:${Math.max(0, Math.min(100, v || 0))}%"></span></span>`;
  const dayDate = (day) => new Date(`${day}T00:00:00Z`);
  const dayString = (value) => {
    const d = value instanceof Date ? value : dayDate(value);
    return d.toISOString().slice(0, 10);
  };
  const addDays = (day, count) => {
    const d = dayDate(day);
    d.setUTCDate(d.getUTCDate() + count);
    return dayString(d);
  };
  const weekStart = (day) => {
    const d = dayDate(day);
    const offset = (d.getUTCDay() + 6) % 7;
    return addDays(day, -offset);
  };
  const dayLabel = (day) => {
    const d = dayDate(day);
    return `${d.getUTCMonth() + 1}/${d.getUTCDate()}`;
  };
  const historyRange = (historyDays, offset) => {
    const days = historyDays.filter(Boolean).sort();
    if (!days.length) return null;
    const latestDay = days[days.length - 1];
    const earliest = weekStart(days[0]);
    const firstHistoryWeek = addDays(weekStart(latestDay), -7);
    const maxOffset = dayDate(firstHistoryWeek) < dayDate(earliest)
      ? 0
      : Math.floor((dayDate(firstHistoryWeek) - dayDate(earliest)) / 604800000) + 1;
    const selectedOffset = Math.max(0, Math.min(offset, maxOffset));
    if (selectedOffset === 0) {
      return { start: addDays(latestDay, -6), end: latestDay, maxOffset, offset: selectedOffset, recent: true };
    }
    const start = addDays(firstHistoryWeek, -7 * (selectedOffset - 1));
    return { start, end: addDays(start, 6), maxOffset, offset: selectedOffset, recent: false };
  };
  const coverageRange = (languages) => {
    const days = Object.values(languages).flatMap((dataset) => (dataset.history || []).map((row) => row.day));
    const range = historyRange(days, STATE.coverageWeekOffset);
    if (range) STATE.coverageWeekOffset = range.offset;
    return range;
  };
  const coverageTrend = (history, selectedWeek) => {
    if (!selectedWeek) return '';
    const w = 800, h = 210, left = 58, right = 18, top = 12, bottom = 34;
    const plotW = w - left - right, plotH = h - top - bottom;
    const byDay = new Map(history.filter((row) => row.day).map((row) => [row.day, row]));
    const slots = Array.from({ length: 7 }, (_, index) => {
      const day = addDays(selectedWeek, index);
      return { day, row: byDay.get(day) || null };
    });
    const values = slots.filter((slot) => slot.row?.totals?.lines?.percentage != null)
      .map((slot) => Number(slot.row.totals.lines.percentage));
    if (!values.length) {
      return `<div class="coverage-week-empty">${slots.map((slot) => `<span>${dayLabel(slot.day)}</span>`).join('')}<strong>该周没有完整覆盖率结果</strong></div>`;
    }
    const rawMin = Math.min(...values), rawMax = Math.max(...values);
    const margin = Math.max((rawMax - rawMin) * 0.18, 0.5);
    const paddedMin = Math.max(0, rawMin - margin), paddedMax = Math.min(100, rawMax + margin);
    const roughStep = Math.max((paddedMax - paddedMin) / 4, 0.1);
    const magnitude = 10 ** Math.floor(Math.log10(roughStep));
    const fraction = roughStep / magnitude;
    const tickStep = (fraction <= 1 ? 1 : fraction <= 2 ? 2 : fraction <= 5 ? 5 : 10) * magnitude;
    const yMin = Math.max(0, Math.floor(paddedMin / tickStep) * tickStep);
    const yMax = Math.min(100, Math.ceil(paddedMax / tickStep) * tickStep);
    const yRange = yMax - yMin || 1;
    const pts = slots.map((slot, index) => {
      if (!slot.row) return null;
      const value = Number(slot.row.totals.lines.percentage);
      return {
        x: left + (index * plotW) / 6,
        y: top + ((yMax - value) / yRange) * plotH,
        value,
        row: slot.row,
        day: slot.day,
      };
    });
    const segments = [];
    for (const point of pts) {
      if (!point) {
        if (segments.length && segments[segments.length - 1].length) segments.push([]);
        continue;
      }
      if (!segments.length) segments.push([]);
      segments[segments.length - 1].push(point);
    }
    const populated = segments.filter((segment) => segment.length);
    const paths = populated.map((segment) => segment.map((point, index) => `${index ? 'L' : 'M'}${point.x.toFixed(1)},${point.y.toFixed(1)}`).join(' '));
    const baseY = top + plotH;
    const areas = populated.filter((segment) => segment.length > 1).map((segment) => {
      const path = segment.map((point, index) => `${index ? 'L' : 'M'}${point.x.toFixed(1)},${point.y.toFixed(1)}`).join(' ');
      return `${path} L${segment[segment.length - 1].x.toFixed(1)},${baseY} L${segment[0].x.toFixed(1)},${baseY} Z`;
    });
    const ticks = Array.from({ length: Math.round((yMax - yMin) / tickStep) + 1 }, (_, index) => yMin + tickStep * index);
    const yAxis = ticks.map((value) => {
      const y = top + ((yMax - value) / yRange) * plotH;
      const label = tickStep < 1 ? value.toFixed(1) : value.toFixed(0);
      return `<line class="coverage-grid" x1="${left}" y1="${y.toFixed(1)}" x2="${w - right}" y2="${y.toFixed(1)}"></line><text class="coverage-y-label" x="${left - 9}" y="${(y + 4).toFixed(1)}" text-anchor="end">${label}%</text>`;
    }).join('');
    const xAxis = slots.map((slot, index) => {
      const x = left + (index * plotW) / 6;
      const anchor = index === 0 ? 'start' : index === 6 ? 'end' : 'middle';
      return `<text class="coverage-x-label" x="${x.toFixed(1)}" y="${h - 8}" text-anchor="${anchor}">${dayLabel(slot.day)}</text>`;
    }).join('');
    const dots = pts.filter(Boolean).map((point) => {
      const label = `${date(point.row.created_at)} · ${pct(point.value)}\n${point.row.kind === 'nightly' ? 'nightly' : '完整门禁'} · ${(point.row.sha || '').slice(0, 12)}\n${point.row.artifact || ''}`;
      return `<circle class="coverage-dot" cx="${point.x.toFixed(1)}" cy="${point.y.toFixed(1)}" r="4"></circle><circle class="coverage-hit" cx="${point.x.toFixed(1)}" cy="${point.y.toFixed(1)}" r="11"${tip(label)}></circle>`;
    }).join('');
    return `<svg class="coverage-trend" viewBox="0 0 ${w} ${h}" role="img" aria-label="完整行覆盖率历史趋势">${yAxis}<line class="coverage-axis" x1="${left}" y1="${top}" x2="${left}" y2="${baseY}"></line><line class="coverage-axis" x1="${left}" y1="${baseY}" x2="${w - right}" y2="${baseY}"></line>${areas.map((area) => `<path class="coverage-area" d="${area}"></path>`).join('')}${paths.map((path) => `<path class="coverage-line" d="${path}"></path>`).join('')}${dots}${xAxis}</svg>`;
  };
  // CI history lanes: one row per trigger lane, one column per day on a shared axis.
  // The collector buckets days and orders runs, so a column simply stacks them top-down.
  const LANE_SOURCE = { pr: 'CI · pull_request', main: 'CI · 默认分支 push / 手动', merge_queue: 'merge_group · 合并队列', daily: 'Nightly · 定时 / 手动', weekly: 'Weekly · 定时（每周）', biweekly: 'Bi-weekly · 定时（每两周）', release: 'Release · 版本运行' };
  const laneSource = (L, key) => (key === 'main' && L.branch ? `CI · ${L.branch} push / 手动` : LANE_SOURCE[key] || '');
  // A scheduled layer is a calendar promise, so the head can say how many days should have
  // carried a run and how many did. It counts days, not runs — two runs on one day are one
  // day — and it only looks at days this lane actually reached: a hatched day is unread,
  // never missing. With no run at all the lane has nothing to measure, so it says so.
  const laneCadence = (lane, axis) => {
    const per = lane.cadence_days, runs = lane.days || [], history = lane.history || [];
    if (!per || !runs.length) return '';
    // A day counts once it has a run of its own or a stored count; null means unreached.
    const ran = (i) => runs[i].length > 0 || Boolean(history[i] && Object.values(history[i]).some(Boolean));
    if (!runs.some((_, i) => ran(i))) return '';
    const after = lane.collected_since ? axis.findIndex((day) => day >= lane.collected_since) : 0;
    if (after < 0) return ''; // every day here is unread; the hatched cells already say so
    // The axis ends on today, which is not over yet, so its slot is not expected — but a run
    // that already happened today still counts as one that happened.
    const span = axis.length - after - 1;
    if (span <= 0) return '';
    const actual = runs.filter((_, i) => i >= after && ran(i)).length;
    const expected = Math.ceil(span / per);
    const short = Math.max(0, expected - actual);
    const text = `按每 ${per} 天一次的节奏，这 ${span} 个完整的日子里应有 ${expected} 天有运行，实际 ${actual} 天${short ? `，估算缺 ${short} 天` : ''}。\n只数有运行的天数：同一天跑多次仍算一天；具体命中哪一天由 cron 决定，这里不核对日期；今天还没过完，不计入应跑。`;
    return `<span class="ci-lane-cad"${tip(text)}>节奏 ${per} 天 · 应 ${expected} 天 · 实 ${actual} 天${short ? ` · 估算缺 ${short}` : ''}</span>`;
  };
  const LANE_OUTCOMES = [['success', '成功'], ['failure', '失败/超时'], ['cancelled', '取消'], ['running', '运行中'], ['other', '其他（待批准等）']];
  const LANE_EVENT = { schedule: 'schedule · 定时', workflow_dispatch: 'workflow_dispatch · 手动' };
  const LANE_STACK = 10; // runs visible per day before that column scrolls
  const laneDay = (iso) => { const [, m, d] = iso.split('-').map(Number); return `${m}/${d}`; };
  // Run time short enough to print inside a day cell: 45s, 18m, 1h05.
  const laneTime = (s) => (s == null ? '' : s < 60 ? `${s}s` : s < 3600 ? `${Math.floor(s / 60)}m` : `${Math.floor(s / 3600)}h${String(Math.floor((s % 3600) / 60)).padStart(2, '0')}`);
  const laneRun = (lane, day, r, zone) => {
    const pr = r.pr ? ` · PR #${r.pr}${r.pr_linked ? '' : '（按分支推断）'}` : '';
    const text = [
      `${r.workflow} · ${LANE_EVENT[r.event] || r.event || '未知事件'}${pr}`,
      `${CONCLUSION_NAME[r.conclusion] || CONCLUSION_NAME[r.status] || r.conclusion || r.status || '未知'}${r.duration_s != null ? ` · 耗时 ${dur(r.duration_s)}` : ''}${r.attempt > 1 ? ` · 第 ${r.attempt} 次尝试` : ''}`,
      `${laneDay(day)} ${r.time}（${zone}）`,
      `${lane === 'release' ? '标签' : '分支'} ${r.branch || '—'}${r.sha ? ` · ${r.sha}` : ''}`,
      r.title,
    ].filter(Boolean).join('\n');
    const href = /^https:\/\//.test(r.url || '') ? r.url : '#';
    return `<a class="ci-run ${esc(r.outcome)}" href="${esc(href)}" target="_blank" rel="noopener" aria-label="${esc(text)}"${tip(text)}>${esc(laneTime(r.duration_s))}</a>`;
  };
  const ciLanes = (L, { notes: withNotes = true, history: totals = null } = {}) => {
    if (!L) return empty('分层历史会在下一次采集后出现');
    const zone = L.zone || 'UTC+8';
    // A day inside the stored range was read whole by some earlier collection, so an empty
    // one means nothing ran there: only the days outside it can be unread.
    const stored = (day) => !!(totals && totals.first_day && day >= totals.first_day
      && (!totals.final_through || day <= totals.final_through));
    // Each lane pages its own trigger, so a lane hatches only the days it did not reach.
    // The boundary day is only partly read, so it hatches too.
    const uncollected = (lane, day) => !stored(day) && lane.collected_since && day <= lane.collected_since;
    const gaps = L.lanes.some((lane) => lane.collected_since);
    // Days the stored history holds instead of this collection's runs: same colours, no run links.
    const hasHistory = L.lanes.some((lane) => (lane.history || []).some(Boolean));
    const histCell = (lane, day, hist) => {
      const total = LANE_OUTCOMES.reduce((n, [key]) => n + (hist[key] || 0), 0);
      const parts = LANE_OUTCOMES.filter(([key]) => hist[key]).map(([key, name]) => `${name} ${hist[key]}`).join(' · ');
      const text = `${laneDay(day)} · ${lane.label} ${total} 次（每日汇总）\n${parts}\n逐次明细只保留本机最近回读的日期。`;
      return `<div class="ci-lane-day aggregate" role="cell"${tip(text)}><div class="ci-day-bar">${LANE_OUTCOMES.filter(([key]) => hist[key]).map(([key]) => `<i class="ci-run ${key}" style="flex:${hist[key]}"></i>`).join('')}</div></div>`;
    };
    const outcomes = (runs) => LANE_OUTCOMES.map(([key, name]) => [name, runs.filter((r) => r.outcome === key).length]).filter(([, count]) => count).map(([name, count]) => `${name} ${count}`).join(' · ');
    const rows = Object.keys(LANE_SOURCE).map((key) => L.lanes.find((lane) => lane.key === key)).filter(Boolean).map((lane) => {
      const s = lane.summary;
      const counts = [['成功', s.success], ['失败', s.failure], ['取消', s.cancelled], ['运行中', s.running], ...(s.other ? [['其他', s.other]] : [])];
      const head = `<div class="ci-lane-head" role="rowheader"><b>${esc(lane.label).replace(/\//g, '/<wbr>')}</b><span class="ci-lane-src">${esc(laneSource(L, lane.key))}</span>`
        + `<span class="ci-lane-rate">成功率 ${pct(s.success_rate)}</span>`
        + laneCadence(lane, L.days)
        + (s.median_duration_s != null ? `<span class="ci-lane-time">中位耗时 ${dur(s.median_duration_s)}</span>` : '')
        + `<span class="ci-lane-sum">${s.total ? counts.map(([name, count]) => `<span>${name} ${count}</span>`).join(' · ') : lane.cadence_days ? '窗口内没有 run（还没有匹配的定时工作流跑过）' : '窗口内没有 run'}</span></div>`;
      const days = lane.days.map((runs, i) => {
        const day = L.days[i];
        const hist = (lane.history || [])[i];
        if (!runs.length && hist) return histCell(lane, day, hist);
        if (!runs.length && uncollected(lane, day)) return `<div class="ci-lane-day uncollected" role="cell"${tip(`${laneDay(day)} 未采集`)}></div>`;
        const more = runs.length > LANE_STACK ? `<span class="ci-day-more">${runs.length}</span>` : '';
        const note = runs.length ? tip(`${laneDay(day)} · ${lane.label} ${runs.length} 次\n${outcomes(runs)}`) : '';
        return `<div class="ci-lane-day${more ? ' dense' : ''}" role="cell"${note}><div class="ci-day-stack">${runs.map((r) => laneRun(lane.key, day, r, zone)).join('')}</div>${more}</div>`;
      }).join('');
      return `<div class="ci-lane-row" role="row" data-lane="${esc(lane.key)}">${head}${days}</div>`;
    }).join('');
    const axis = L.days.map((day, i) => `<div class="ci-axis-day" role="columnheader">${i === 0 || day.endsWith('-01') ? laneDay(day) : Number(day.slice(8))}</div>`).join('');
    const history = totals;
    const notes = [
      '成功率 = 成功 ÷（成功 + 失败/超时），取消、运行中与其他不计入；重跑按最后一次尝试着色，仍放在 run 创建的那天。',
      '耗时为最后一次尝试从开始到结束的时间；中位耗时只统计成功与失败的运行，运行中的没有耗时。',
      '按 run ID 展示 PR、分支门禁、合并队列、Daily、Weekly、Bi-weekly、版本七层；merge_group 优先归入合并队列，工作流名里的 bi-weekly 先于 weekly 匹配。',
      L.lanes.some((lane) => lane.cadence_days) ? 'Daily / Weekly / Bi-weekly 是日历承诺：标出「节奏 N 天 · 应 M 天 · 实 K 天」，只按有运行的天数估算，不核对 cron 落在具体哪一天；这三层都从 schedule 列表回读。' : '',
      gaps ? '斜纹空格表示该层那天还没有采集到（各层按自己的触发事件各自回读），不代表没有运行；有格子的日期不受影响。' : '',
      hasHistory ? '色块格是该日本地历史保存的逐层结论分布（一次运行一块，悬停可看数量），没有逐次链接；有 run 的日期仍显示逐次记录。' : '',
      history && history.first_day ? `本地历史从 ${history.first_day} 起记录${history.final_through ? `，已冻结到 ${history.final_through}` : ''}（${history.run_days} 天 · ${history.runs} 次运行；PR ${history.prs} 个 · Issue ${history.issues} 个）。` : '',
    ].filter(Boolean);
    const legendItems = LANE_OUTCOMES.map(([key, name]) => `<span><i class="ci-run ${key}"></i>${esc(name)}</span>`).join('') + (gaps ? '<span><i class="ci-lane-day uncollected"></i>未采集</span>' : '') + (hasHistory ? '<span><span class="ci-day-bar ci-legend-bar"><i class="ci-run success" style="flex:1"></i><i class="ci-run failure" style="flex:1"></i></span>每日汇总（历史）</span>' : '');
    return `<div class="ci-lanes-scroll"><div class="ci-lanes" role="table" aria-label="CI 分层历史" style="--days:${L.days.length}">${rows}<div class="ci-lane-row ci-axis" role="row"><div class="ci-lane-head" role="rowheader"></div>${axis}</div></div></div>`
      + `<div class="legend ci-legend">${legendItems}</div>${withNotes ? `<ul class="notes ci-lane-notes">${notes.map((x) => `<li>${esc(x)}</li>`).join('')}</ul>` : ''}`;
  };
  // Narrow screens scroll the day axis. Stay on the newest day unless the reader scrolled away.
  const pinLanes = (keep = {}) => document.querySelectorAll('.ci-lanes-scroll').forEach((el) => {
    if (!el.clientWidth) return;
    const saved = keep[el.closest('.tab')?.id];
    if (saved != null) { el.scrollLeft = saved; el.dataset.away = '1'; } else if (!el.dataset.away) el.scrollLeft = el.scrollWidth;
  });
  // Charts the reader scrolled away from the newest day, by tab, so a refresh keeps their place.
  const lanePositions = () => Object.fromEntries([...document.querySelectorAll('.ci-lanes-scroll')].filter((el) => el.dataset.away).map((el) => [el.closest('.tab')?.id, el.scrollLeft]));
  // The Issue / PR list in board form renders through board.js into the page's mount point.
  const mountBoard = () => {
    const scope = { issues: 'issue', prs: 'pr' }[STATE.tab];
    if (scope && STATE.views[STATE.tab] === 'board') { try { window.GSBBoard?.mount(scope); } catch (err) { console.error(err); } }
  };
  // Branch lines: CI, E2E and Coverage show one long-lived branch at a time. PR runs
  // belong to the branch they target; sections hold the default line.
  const currentLine = (snap) => { const lines = snap?.lines || []; return lines.find((l) => l.key === STATE.line) || lines[0] || { key: '', ref: snap?.repository?.default_branch, default: true }; };
  const lineSection = (snap, name) => { const line = currentLine(snap); return line.default ? snap.sections[name] : snap.line_sections?.[line.key]?.[name]; };
  const lineBar = (snap) => {
    const lines = snap.lines || [], line = currentLine(snap);
    if (lines.length < 2) return '';
    return `<div class="line-bar"><div class="seg line-switch" role="group" aria-label="分支线"><span class="seg-label">分支线</span>${lines.map((l) => `<button type="button" class="${l.key === line.key ? 'on' : ''}" data-line="${esc(l.key)}" aria-pressed="${l.key === line.key}">${esc(l.ref)}</button>`).join('')}</div>`
      + `<span class="muted">当前 <code>${esc(line.ref)}</code>：按运行分支及 PR 目标分支归类，按 PR、分支门禁、合并队列、Daily 与版本展示；各分支线的数据互不混合。</span></div>`;
  };
  // The word for a line's own branch runs: 主干 on the default branch, the full branch name elsewhere.
  const trunkName = (line) => (line.default ? '主干' : ` ${line.ref} 分支`);
  const labelChips = (labels) => labels.map((l) => `<span class="label-chip"><span class="sw" style="background:#${esc(l.color || '999')}"></span>${esc(l.name)}</span>`).join('');

  /** Sortable table. cols: [{key,label,num,render,sort}] ; rows: objects. Sorting is client-side by id. */
  const table = (id, cols, rows, opts = {}) => {
    const sort = STATE.sort[id] || opts.defaultSort || null;
    let data = rows.slice();
    if (sort) {
      const col = cols.find((c) => c.key === sort.key);
      const getter = col?.sort || ((r) => r[sort.key]);
      data.sort((a, b) => {
        const va = getter(a), vb = getter(b);
        if (va == null && vb == null) return 0;
        if (va == null) return 1;
        if (vb == null) return -1;
        return (va > vb ? 1 : va < vb ? -1 : 0) * (sort.dir === 'desc' ? -1 : 1);
      });
    }
    if (opts.limit) data = data.slice(0, opts.limit);
    if (!data.length) return empty(opts.emptyText || '暂无数据');
    const head = cols.map((c) => `<th class="${c.num ? 'num' : ''} ${c.sortable === false ? '' : 'sortable'}" data-table="${id}" data-key="${c.key}">${esc(c.label)}${sort && sort.key === c.key ? (sort.dir === 'desc' ? ' ▼' : ' ▲') : ''}</th>`).join('');
    const body = data.map((r) => `<tr>${cols.map((c) => `<td class="${c.num ? 'num' : ''}">${c.render ? c.render(r) : esc(r[c.key])}</td>`).join('')}</tr>`).join('');
    return `<div class="table-wrap"><table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>${opts.limit && rows.length > opts.limit ? `<div class="muted" style="margin-top:6px">仅显示前 ${opts.limit} / ${rows.length} 条</div>` : ''}`;
  };

  const KIND_TEXT = { unauthorized: '未授权', forbidden: '权限不足', rate_limited: 'API 限流', not_found: '不存在或无权限', network: '网络错误', server: 'GitHub 服务端错误', internal: '看板内部错误', error: '错误' };
  const errorBanner = (err, what = '') => {
    if (!err) return '';
    const reset = err.reset_at ? `（重置于 ${date(new Date(err.reset_at * 1000).toISOString())}）` : '';
    const hint = err.hint ? `<div class="hint">${esc(err.hint).replace(/`([^`]+)`/g, '<code>$1</code>')}</div>` : '';
    return `<div class="banner error"><span class="icon">⛔</span><div><div class="title">${esc(what)}${KIND_TEXT[err.kind] || err.kind}${err.status ? ` · HTTP ${err.status}` : ''}${reset}</div><div>${esc(err.message)}</div>${hint}${err.trace ? `<details><summary>堆栈</summary><pre class="mono">${esc(err.trace)}</pre></details>` : ''}</div><div class="banner-actions"><button class="btn small" data-action="refresh">重试</button></div></div>`;
  };
  const notesList = (notes) => (notes && notes.length ? `<ul class="notes">${notes.map((x) => `<li><b>${esc(x.what || x.key)}</b>：${esc(x.message)}${x.hint ? ` <span class="muted">${esc(x.hint)}</span>` : ''}</li>`).join('')}</ul>` : '');
  const sectionState = (sec, name) => {
    if (!sec) return `<div class="banner warn"><span class="icon">⏳</span><div><div class="title">${esc(name)} 尚未采集</div><div>当前已发布快照没有这部分数据。</div></div></div>`;
    if (sec.status === 'error') return errorBanner(sec.error, `${name}：`);
    return notesList(sec.notes);
  };

  // ------------------------------------------------------------ renderers
  // Issue and PR lists switch between the table and the local board; the choice stays in this browser.
  const viewSwitch = (tab) => `<div class="seg view-switch" data-work-view="${tab}" role="group" aria-label="列表形式">${[['table', '表格'], ['board', '看板']].map(([v, l]) => `<button type="button" class="${STATE.views[tab] === v ? 'on' : ''}" data-val="${v}" aria-pressed="${STATE.views[tab] === v}">${l}</button>`).join('')}</div>`;
  const listHead = (tab, title, sub) => `<div class="section-head list-head"><h2>${esc(title)}</h2><span class="sub">${sub}</span><span class="grow"></span>${viewSwitch(tab)}</div>`;
  const boardMount = (scope) => `<div class="work-board" data-scope="${scope}"><div class="skeleton"><span class="spinner"></span>装配看板…</div></div>`;

  // Open-age pie above each open list: same bucket boundaries as the collector's aging
  // summary ([0,7), [7,30), [30,90), [90,∞)), computed from the items the list shows.
  const AGE_BUCKETS = [['<7d', 0, 7], ['7-30d', 7, 30], ['30-90d', 30, 90], ['>90d', 90, null]];
  const AGE_BUCKET_COLOR = ['s2', 's4', 's7', 's3'];
  const ageBucketOf = (age) => {
    if (age == null || Number.isNaN(Number(age))) return -1;
    return AGE_BUCKETS.findIndex(([, lo, hi]) => age >= lo && (hi == null || age < hi));
  };
  const ageBucketCounts = (items) => {
    const counts = AGE_BUCKETS.map(() => 0);
    items.forEach((i) => { const k = ageBucketOf(i.age_days); if (k >= 0) counts[k] += 1; });
    return counts;
  };
  // Donut chart: every drawn sector is a focusable button; zero-count buckets only appear
  // in the legend as plain text. Clicking a sector or legend entry filters the list below.
  const agePie = (tab, items, unit) => {
    const counts = ageBucketCounts(items), total = counts.reduce((a, b) => a + b, 0);
    if (!total) return empty(`开放${unit}都没有年龄数据`);
    const sel = STATE.ageFilter[tab];
    const cx = 90, cy = 90, rO = 82, rI = 46;
    const point = (r, a) => [cx + r * Math.cos(a), cy + r * Math.sin(a)];
    const sectors = [];
    let angle = -Math.PI / 2;
    counts.forEach((count, k) => {
      if (!count) return;
      const span = (count / total) * Math.PI * 2, a0 = angle, a1 = angle + span;
      angle = a1;
      const on = sel === k, share = (count / total) * 100;
      const [x0, y0] = point(rO, a0), [u0, v0] = point(rI, a0);
      let d;
      if (span >= Math.PI * 2 - 1e-9) {
        // A lone sector is a full ring: two half arcs each way, since a 360° arc collapses.
        const [x1, y1] = point(rO, a0 + Math.PI), [u1, v1] = point(rI, a0 + Math.PI);
        d = `M${x0.toFixed(2)},${y0.toFixed(2)} A${rO},${rO} 0 1 1 ${x1.toFixed(2)},${y1.toFixed(2)} A${rO},${rO} 0 1 1 ${x0.toFixed(2)},${y0.toFixed(2)} L${u0.toFixed(2)},${v0.toFixed(2)} A${rI},${rI} 0 1 0 ${u1.toFixed(2)},${v1.toFixed(2)} A${rI},${rI} 0 1 0 ${u0.toFixed(2)},${v0.toFixed(2)} Z`;
      } else {
        const [x1, y1] = point(rO, a1), [u1, v1] = point(rI, a1), large = span > Math.PI ? 1 : 0;
        d = `M${x0.toFixed(2)},${y0.toFixed(2)} A${rO},${rO} 0 ${large} 1 ${x1.toFixed(2)},${y1.toFixed(2)} L${u1.toFixed(2)},${v1.toFixed(2)} A${rI},${rI} 0 ${large} 0 ${u0.toFixed(2)},${v0.toFixed(2)} Z`;
      }
      sectors.push(`<path class="age-sector${on ? ' on' : ''}" d="${d}" fill="var(--${AGE_BUCKET_COLOR[k]})" role="button" tabindex="0" data-age-tab="${tab}" data-age-filter="${k}" aria-pressed="${on}" aria-label="筛选开启时长 ${esc(AGE_BUCKETS[k][0])} 的${unit}：${n(count)} 个，占 ${share.toFixed(1)}%"${tip(`${AGE_BUCKETS[k][0]}：${n(count)} 个（${share.toFixed(1)}%）`)}></path>`);
    });
    const center = `<text class="age-total" x="${cx}" y="${cy + 1}" text-anchor="middle">${n(total)}</text><text class="age-total-sub" x="${cx}" y="${cy + 18}" text-anchor="middle">开放${unit}</text>`;
    const legend = AGE_BUCKETS.map(([label], k) => {
      const share = ((counts[k] / total) * 100).toFixed(1), sw = `<i style="background:var(--${AGE_BUCKET_COLOR[k]})"></i>`, text = `<span class="age-name">${esc(label)}</span><b>${n(counts[k])}</b><span class="muted">${share}%</span>`;
      if (!counts[k]) return `<li><span class="age-key zero">${sw}${text}</span></li>`;
      const on = sel === k;
      return `<li><button type="button" class="age-key${on ? ' on' : ''}" data-age-tab="${tab}" data-age-filter="${k}" aria-pressed="${on}"${tip(on ? '取消这个时长筛选' : `筛选开启时长 ${label} 的${unit}`)}>${sw}${text}</button></li>`;
    }).join('');
    return `<div class="age-pie" data-age-pie="${tab}"><svg class="age-pie-svg" viewBox="0 0 180 180" role="img" aria-label="开放${unit}开启时长分布">${sectors.join('')}${center}</svg><ul class="age-legend">${legend}</ul></div>`;
  };
  const ageChip = (tab) => {
    const sel = STATE.ageFilter[tab];
    return sel == null ? '' : `<span class="chip">开启时长：${esc(AGE_BUCKETS[sel][0])} <button type="button" data-age-tab="${tab}" data-age-clear aria-label="清除开启时长筛选">×</button></span>`;
  };
  const openListHeader = (tab, items, unit, sub, filters = '') => `<div class="card open-list-header">
    <div class="age-overview"><h3>开启时长</h3><p class="sub">点击扇区或图例筛选，再次点击取消</p>${agePie(tab, items, unit)}</div>
    <div class="open-list-controls">${listHead(tab, `开放 ${unit}`, sub)}
      ${STATE.views[tab] === 'board' ? '<div class="open-board-controls"></div>' : filters}
      <div class="age-filter-slot">${ageChip(tab)}</div>
    </div>
  </div>`;
  function setAgeFilter(tab, value, focusBucket) {
    const { scrollX, scrollY } = window, panel = $(`#tab-${tab}`);
    // Shorter results must still leave enough document height to restore this viewport.
    const top = panel.getBoundingClientRect().top + scrollY;
    panel.style.minHeight = `${Math.max(0, scrollY + window.innerHeight - top)}px`;
    STATE.ageFilter[tab] = value;
    renderTabs();
    if (focusBucket != null) document.querySelector(`.age-key[data-age-tab="${tab}"][data-age-filter="${focusBucket}"]`)?.focus({ preventScroll: true });
    window.scrollTo({ left: scrollX, top: scrollY, behavior: 'instant' });
  }
  // Totals across test reports, or null when any report has no readable counts.
  const sumCounts = (reports) => (!reports.length || reports.some((r) => !r.counts) ? null
    : Object.fromEntries(['tests', 'passed', 'failed', 'skipped', 'flaky'].map((k) => [k, reports.reduce((sum, r) => sum + (r.counts[k] || 0), 0)])));
  // Latest run of one CI lane, from the lane chart the collector already built.
  const latestInLane = (lane) => {
    for (let i = (lane?.days || []).length - 1; i >= 0; i--) if (lane.days[i].length) return lane.days[i][lane.days[i].length - 1];
    return null;
  };
  const OUTCOME_TEXT = { success: ['成功', 'good'], failure: ['失败', 'bad'], cancelled: ['已取消', ''], running: ['运行中', 'warn'], other: ['待处理', 'warn'] };
  // The newest `count` days of the lane chart, with each lane's summary recomputed for that window.
  const recentLanes = (L, count) => L && ({ ...L, days: L.days.slice(-count),
    lanes: L.lanes.map((lane) => {
      const days = lane.days.slice(-count), runs = days.flat(), by = (o) => runs.filter((r) => r.outcome === o).length;
      const history = lane.history ? lane.history.slice(-count) : null;
      // A day the stored history holds instead of runs contributes its saved counts.
      const extra = { success: 0, failure: 0, cancelled: 0, running: 0, other: 0 };
      (history || []).forEach((hist, i) => { if (hist && !days[i].length) Object.keys(extra).forEach((key) => { extra[key] += hist[key] || 0; }); });
      const success = by('success') + extra.success, failure = by('failure') + extra.failure;
      const times = runs.filter((r) => (r.outcome === 'success' || r.outcome === 'failure') && r.duration_s != null).map((r) => r.duration_s).sort((a, b) => a - b);
      const median = times.length ? Math.floor(times.length % 2 ? times[(times.length - 1) / 2] : (times[times.length / 2 - 1] + times[times.length / 2]) / 2) : null;
      const from = L.days[L.days.length - count];
      // The boundary day is only partly read, so keep the bound when it lands on it.
      return { ...lane, days, ...(history ? { history } : {}), collected_since: lane.collected_since && (!from || lane.collected_since >= from) ? lane.collected_since : null, summary: { total: runs.length + extra.success + extra.failure + extra.cancelled + extra.running + extra.other, success, failure, cancelled: by('cancelled') + extra.cancelled, running: by('running') + extra.running, other: by('other') + extra.other, success_rate: success + failure ? Math.round((success * 1000) / (success + failure)) / 10 : null, median_duration_s: median } };
    }) });

  // ------------------------------------------------------------ morning brief
  // One card for the release manager: verdict, last night, release readiness and
  // the deduplicated actions. Everything below it is the detailed evidence.
  const MORNING_TONE = { critical: 'bad', warn: 'warn', good: 'good' };
  const MORNING_LEVEL = { critical: '红', warn: '黄', good: '绿' };
  const MORNING_STATE = { not_due: '未到期', blocked: '候选阻塞', ready: '候选就绪', pr_open: 'PR 待合并', pr_failing: 'PR 检查失败' };
  const KIND_LABEL = { infra: '基础设施', flake: '不稳定', regression: '回归', model: '模型/网关', config: '配置', test: '测试缺口', security: '安全', perf: '性能', docs: '文档', unknown: '待定' };
  const SEV_TONE = { critical: 'critical', high: 'warn',…30075 tokens truncated…
      ? `<a class="perf-night ${state.tone}" href="${esc(night.url)}" target="_blank" rel="noopener"${tip(label)}>${inner}</a>`
      : `<span class="perf-night ${state.tone}"${tip(label)}>${inner}</span>`;
  }).join('')}</div>`;

  function renderPerf(sec) {
    const d = sec?.data;
    let html = sectionState(sec, '夜间性能');
    if (!d) return html;
    const records = d.records || [], nights = d.nights || [], win = d.window || {};
    const currentNight = nights[0];
    const verdict = currentNight?.status || 'MISSING';
    const latest = d.latest, state = perfState(verdict);
    const currentEvidence = Boolean(currentNight && latest &&
      currentNight.run_id === latest.run_id && currentNight.attempt === latest.attempt);
    const scope = latest?.scope || {}, breaches = currentEvidence ? latest?.breaches || [] : [];
    const comparable = latest ? records.filter((rec) => perfScopeKey(rec.scope) === perfScopeKey(scope)) : [];
    const excluded = records.length - comparable.length;
    const missing = nights.filter((night) => night.status === 'MISSING');
    html += sectionHead('夜间真实模型性能', '真实模型 soak 的跨夜对比，数据取自 Nightly 的 soak 产物；建议性监控，回归只开/更新 issue，不阻塞 Nightly 与发版（ADR-0021 修正 16）');
    html += tiles([
      { label: '最近判定', value: state.text, tone: state.tone, sub: state.hint },
      { label: '最近一次 Nightly', value: currentNight ? shortDate(currentNight.created_at) : '—', href: currentNight?.url,
        sub: currentNight ? `${shortDateTime(currentNight.created_at)}${(currentNight.attempt || 1) > 1 ? ` · 第 ${currentNight.attempt} 次尝试` : ''} · ${currentEvidence ? '有性能评估' : perfReason(currentNight)}` : '窗口内没有 Nightly' },
      { label: '最近有证据的模型', value: scope.model ? esc(scope.model) : '—', tone: latest && !currentEvidence ? 'warn' : '',
        sub: [latest && !currentEvidence && `历史报告 ${shortDate(latest.created_at || latest.started_at)}`, scope.agent && `代理 ${esc(scope.agent)}`, scope.max_calls != null && `上限 ${n(scope.max_calls)} 次调用`, scope.agent_timeout != null && `超时 ${n(scope.agent_timeout)}s`].filter(Boolean).join(' · ') || '没有可读报告' },
      { label: '已评估夜晚', value: `${n(win.assessed)}<small>/ ${n(win.nights)}</small>`, tone: win.nights && win.assessed === win.nights ? 'good' : win.nights ? 'warn' : '',
        sub: `近 ${n(win.nights)} 次主干 Nightly；基线取最近 3 个同配置的通过夜` },
      { label: '本夜越界指标', value: currentEvidence ? n(breaches.length) : '—', tone: breaches.length ? 'bad' : currentEvidence && verdict === 'STABLE' ? 'good' : 'warn',
        sub: breaches.length ? breaches.map((key) => PERF_METRIC[key]?.label || key).join(' · ') : verdict === 'STABLE' ? '全部三项可比且未越界' : '不能以 0 越界推断为性能稳定' },
    ]);
    const decision = verdict === 'REGRESSION' ? '需调查性能回归（建议性告警）'
      : verdict === 'STABLE' ? '最近一夜三项指标可比，未见越界'
        : verdict === 'INCOMPLETE' ? '最近一夜有测量，但尚不足以给出完整结论'
          : '最近一夜缺少可判定证据';
    html += `<div class="card perf-decision ${state.tone}"><h3>版本经理判读：${esc(decision)}</h3>
      <p>本页只评估 Nightly 的真实模型 soak，不代表端到端应用/GUI 验收。${currentNight && !currentEvidence ? `最近一次缺证：${esc(perfReason(currentNight))}。` : ''}
      ${latest && !currentEvidence ? `最近有证据的报告来自 ${link(latest.url, shortDate(latest.created_at || latest.started_at))}，不得当作最新一夜的结论。` : ''}
      本监控只开/更新告警 Issue，是否发版仍以正式 CI、Nightly 和版本验收门禁为准。</p>
      <div class="perf-decision-links">${currentNight?.url ? link(currentNight.url, '核查最新 Nightly') : ''}
      ${latest?.url ? link(latest.url, '最近评估运行') : ''}
      ${link(`${STATE.snap.repo_url}/issues/1287`, '跨场景性能与成本证据 #1287')}
      ${link(`${STATE.snap.repo_url}/issues/1293`, 'GUI E2E 证据 #1293')}</div></div>`;
    if (!latest) {
      html += `<div class="banner warn"><span class="icon">⏳</span><div><div class="title">还没有可读的性能评估</div><div>最近 ${n(win.nights)} 次 Nightly 都没有留下 soak-perf.json；这不等于性能通过。</div></div></div>`;
    } else {
      html += sectionHead(currentEvidence ? '最新指标与可比趋势' : '历史观测（非最近一夜）', `仅连接相同代理、模型、调用上限与超时配置的夜晚：${n(comparable.length)} 个观测；隔离其他配置 ${n(excluded)} 夜。指标上限由每夜自己的可比基线计算`);
      html += `<div class="perf-metrics">${Object.keys(PERF_METRIC).map((name) => perfMetricCard(comparable, name, currentEvidence)).join('')}</div>
        <p class="muted small perf-footnote">P95 = 物理模型请求耗时，非 GUI/整个任务的 P95；Token 是调用量代理，不是美元成本。趋势点少时只能看观测，不能证明长期改善；不同配置绝不连线。失败率为零也须检查请求样本数。</p>`;
    }
    const alerts = d.alerts || [];
    html += `<div class="grid wide" style="margin-top:12px">
      ${card('最近夜晚', perfNights(nights) + `<div class="perf-legend">${Object.values(PERF_STATE).map((s) => badge(s.text, s.tone)).join('')}</div><div class="muted small" style="margin-top:8px">每格一次 Nightly，从旧到新；没有评估产物的夜晚标为“无评估”，不按通过计算。</div>`, { sub: `近 ${n(nights.length)} 次主干 Nightly` })}
      ${card('性能告警 Issue', alerts.length ? `<ul class="checks">${alerts.map((a) => `<li>${a.state === 'open' ? badge('开放', 'bad') : badge('已关闭', 'good')} ${link(a.url, `#${a.number} ${esc(a.title)}`)} <span class="muted">${ago(a.updated_at)}</span></li>`).join('')}</ul>` : empty('没有性能回归告警；回归时由 Nightly 自动开/更新 issue'), { sub: '恢复后由同一脚本自动关闭' })}
    </div>`;
    if (missing.length) {
      html += `<details class="card perf-missing"${!currentEvidence ? ' open' : ''}>
        <summary>证据缺口：${n(missing.length)} 夜（点开核查原因及运行）</summary>
        <ul class="checks">${missing.map((night) => `<li>${link(night.url, shortDate(night.created_at))} <span class="muted"><code>${esc((night.sha || '').slice(0, 12))}</code> · 第 ${n(night.attempt || 1)} 次尝试 · ${esc(perfReason(night))}</span></li>`).join('')}</ul>
        <p class="muted small">“历史未启用”不属于退化证据；产物缺失、过期或读取失败应核对该次 Actions 的 soak job 与 artifact。不会借用前一次 attempt 的结果。</p>
      </details>`;
    }
    const metricCell = (rec, name) => {
      const row = perfRow(rec, name), value = perfValue(rec, name), { format } = PERF_METRIC[name];
      if (value == null) return '<span class="muted">—</span>';
      return `${format(value)}${row.limit != null ? ` <span class="muted">/ ${format(row.limit)}</span>` : ''}${row.breached ? ` ${badge('越界', 'bad')}` : row.status !== 'OK' ? ` ${badge('基线不全', 'warn')}` : ''}`;
    };
    html += sectionHead('每次评估', '上限 = 基线中位数 × 阈值；基线不全的指标不判定，也不显示为通过');
    html += `<div class="card">${table('t-perf', [
      { key: 'created_at', label: '夜', render: (r) => `${link(r.url, shortDate(r.created_at || r.started_at))}${(r.attempt || 1) > 1 ? ` <span class="muted">#${r.attempt}</span>` : ''}` },
      { key: 'status', label: '判定', render: (r) => badge(perfState(r.status).text, perfState(r.status).tone), sort: (r) => ['REGRESSION', 'INCOMPLETE', 'STABLE'].indexOf(r.status) },
      { key: 'model', label: '模型 / 配置', render: (r) => `${esc(r.scope?.model || '—')}<div class="muted small">${esc(r.scope?.agent || '—')} · cap ${r.scope?.max_calls != null ? n(r.scope.max_calls) : '—'} · timeout ${r.scope?.agent_timeout != null ? `${n(r.scope.agent_timeout)}s` : '默认'}</div>` },
      { key: 'model_latency_p95_s', label: '延迟 P95', num: true, render: (r) => metricCell(r, 'model_latency_p95_s'), sort: (r) => perfValue(r, 'model_latency_p95_s') },
      { key: 'tokens_per_ask', label: '每次提问 token', num: true, render: (r) => metricCell(r, 'tokens_per_ask'), sort: (r) => perfValue(r, 'tokens_per_ask') },
      { key: 'failed_ask_rate', label: '提问失败率', num: true, render: (r) => metricCell(r, 'failed_ask_rate'), sort: (r) => perfValue(r, 'failed_ask_rate') },
      { key: 'history_nights', label: '基线夜', num: true },
      { key: 'artifact', label: '证据', render: (r) => `<code>${esc(r.artifact || '—')}</code><div>${link(r.url, `SHA ${(r.sha || '').slice(0, 10) || '未知'}`)}</div>`, sortable: false },
    ], records, { defaultSort: { key: 'created_at', dir: 'desc' }, emptyText: '还没有可读的性能评估' })}</div>`;
    if ((d.notes || []).length) html += `<div class="card" style="margin-top:12px"><h3>采集说明</h3><ul class="notes">${d.notes.map((note) => `<li>${esc(note)}</li>`).join('')}</ul></div>`;
    html += `<p class="muted small" style="margin-top:12px">数据来源 ${esc(d.source || 'Actions 产物')} · 生成于 ${date(d.generated_at)}</p>`;
    return html;
  }

  // Directory tree over per-file totals. Directories add up their files; a chain of
  // single directories collapses into one row, like compact folders in an editor.
  // Summaries without per-file totals pass their groups instead: each group is a
  // directory leaf carrying its own file count, so the tree stops at that level.
  const coverageTone = (v) => (v == null ? '' : v >= 80 ? 'good' : v >= 50 ? 'warn' : 'bad');
  function coverageTree(language, entries, query, { groups = false } = {}) {
    const metrics = language === 'node' ? ['lines', 'branches', 'functions'] : ['lines', 'branches'];
    const make = (name, path) => ({ name, path, dirs: new Map(), files: [], totals: {}, count: 0 });
    const add = (node, totals, files) => {
      node.count += files;
      for (const m of metrics) { const t = node.totals[m] ||= { covered: 0, total: 0 }; t.covered += totals?.[m]?.covered || 0; t.total += totals?.[m]?.total || 0; }
    };
    const root = make('', '');
    for (const entry of entries) {
      if (query && !entry.path.toLowerCase().includes(query)) continue;
      const parts = entry.path.split('/'), files = groups ? entry.files || 0 : 1;
      let node = root; add(root, entry.totals, files);
      parts.slice(0, -1).forEach((part, i) => {
        if (!node.dirs.has(part)) node.dirs.set(part, make(part, parts.slice(0, i + 1).join('/')));
        node = node.dirs.get(part); add(node, entry.totals, files);
      });
      node.files.push({ name: parts[parts.length - 1], path: entry.path, totals: entry.totals, files: groups ? files : null });
    }
    if (!root.count && !root.files.length) return empty(query ? '没有匹配的路径' : '没有路径');
    const compact = (node) => { while (node.dirs.size === 1 && !node.files.length) { const [only] = node.dirs.values(); node = { ...only, name: `${node.name}/${only.name}` }; } return node; };
    const percent = (t) => (t && t.total ? (t.covered * 100) / t.total : null);
    const describe = (path, totals) => [path, ...metrics.map((m) => `${COVERAGE_METRIC[m]} ${n(totals?.[m]?.covered)} / ${n(totals?.[m]?.total)}（${pct(percent(totals?.[m]))}）`)].join('\n');
    const cells = (totals, files) => metrics.map((m, i) => {
      const v = percent(totals?.[m]);
      return `<span class="cov-cell${i ? '' : ' main'}">${i ? '' : ratioBar(v ?? 0, coverageTone(v))}<span class="${coverageTone(v)}-text">${pct(v)}</span></span>`;
    }).join('') + `<span class="cov-count">${n(totals?.lines?.covered)} / ${n(totals?.lines?.total)}${files == null ? '' : ` · ${n(files)} 个文件`}</span>`;
    const row = (label, totals, files, path) => `<span class="cov-name"${tip(describe(path, totals))}>${label}</span>${cells(totals, files)}`;
    // Lowest line coverage first when asked; paths without lines go last, then by name.
    const lineRate = (item) => percent(item.totals?.lines) ?? Infinity;
    const order = STATE.covSort === 'lines' ? (a, b) => lineRate(a) - lineRate(b) || a.name.localeCompare(b.name) : (a, b) => a.name.localeCompare(b.name);
    const branch = (node, depth) => [...node.dirs.values()].map(compact).sort(order).map((dir) => {
      const key = `${language}:${dir.path}`, open = query || STATE.covOpen.has(key);
      return `<details class="cov-dir" data-cov-path="${esc(key)}"${open ? ' open' : ''} style="--depth:${depth}"><summary class="cov-row">${row(`<span class="cov-toggle" aria-hidden="true"></span>${esc(dir.name)}/`, dir.totals, dir.count, dir.path)}</summary>${branch(dir, depth + 1)}</details>`;
    }).join('') + node.files.slice().sort(order).map((file) => `<div class="cov-row cov-file${groups ? ' cov-group' : ''}" style="--depth:${depth}">${row(groups ? `${esc(file.name)}/` : esc(file.name), file.totals, file.files, file.path)}</div>`).join('');
    const head = `<div class="cov-row cov-head"><span class="cov-name">路径</span>${metrics.map((m) => `<span class="cov-cell">${COVERAGE_METRIC[m]}</span>`).join('')}<span class="cov-count">已覆盖 / 总行数</span></div>`;
    return `<div class="cov-tree" data-language="${language}" style="--metrics:${metrics.length}">${head}${branch(root, 0)}</div>`;
  }
  const COVERAGE_METRIC = { lines: '行', branches: '分支', functions: '函数' };

  function renderCoverage(sec, line) {
    const d = sec?.data;
    let html = sectionState(sec, 'Coverage');
    if (!d) return html;
    const cov = d.coverage || {};
    if (!cov.source) {
      const steps = `<ul class="steps">${(cov.attempts || []).map((a) => `<li><span class="mark ${a.ok ? 'ok' : 'no'}">${a.ok ? '✓' : '✗'}</span><span><b>${esc(a.step)}</b> <span class="muted">${esc(a.detail)}</span></span></li>`).join('')}</ul>`;
      return html + sectionHead('Coverage', '尚无可解析的覆盖率产物')
        + (line.default ? `<div class="banner warn"><span class="icon">▲</span><div><div class="title">等待 ScienceDiscovery 覆盖率工作流首次发布摘要</div><div>每日完整基线成功后，这里会显示整仓趋势和路径明细；PR 与 main 增量随后自动叠加。</div></div></div>`
          : `<div class="banner warn"><span class="icon">▲</span><div><div class="title"><code>${esc(line.ref)}</code> 还没有覆盖率摘要</div><div>该分支的 CI 由目标为它的 PR 和手动运行触发；PR 或手动运行上传覆盖率摘要后，这里显示该分支自己的结果，不借用主干数据。</div></div></div>`)
        + `<div class="card" style="margin-top:12px">${steps}</div>`;
    }
    const languages = cov.languages || {};
    const prs = STATE.snap.sections?.prs?.data || {};
    const prTargetByNumber = new Map(
      ['items', 'recent_merged', 'recent_closed_unmerged']
        .flatMap((key) => prs[key] || [])
        .map((row) => [Number(row.number), row.base]),
    );
    if (!Object.keys(languages).length) {
      const labels = { lines_pct: '行覆盖率', branches_pct: '分支覆盖率', functions_pct: '函数覆盖率', statements_pct: '语句覆盖率' };
      const rows = Object.entries(cov.value || {}).filter(([key, value]) => key !== 'format' && value != null)
        .map(([key, value]) => [labels[key] || key, typeof value === 'number' && key.endsWith('_pct') ? pct(value) : esc(String(value))]);
      return html + sectionHead('Coverage', `来源 ${esc(cov.source)}`) + `<div class="card">${kv(rows)}</div>`;
    }

    const overall = cov.current?.totals || {};
    const overallKind = cov.current?.kind === 'authoritative' ? '权威完整结果' : cov.current?.kind === 'incremental' ? '增量估算' : '部分结果';
    html += sectionHead('Coverage', `${overallKind} · Node.js 与 Python 分开采集，整仓行/分支按计数合并`);
    html += tiles([
      { label: '整仓行覆盖率', value: pct(overall.lines?.percentage), tone: 'good', sub: `${n(overall.lines?.covered)} / ${n(overall.lines?.total)}` },
      { label: '整仓分支覆盖率', value: pct(overall.branches?.percentage), sub: `${n(overall.branches?.covered)} / ${n(overall.branches?.total)}` },
      { label: '数据集', value: Object.keys(languages).length, tone: Object.keys(languages).length === 2 ? 'good' : 'warn', sub: Object.keys(languages).map((key) => key === 'node' ? 'Node.js' : 'Python').join(' + ') },
    ]);

    const selectedRange = coverageRange(languages);
    if (selectedRange) {
      html += `<div class="coverage-week-toolbar" aria-label="覆盖率趋势时间范围">
        <button class="btn small" data-coverage-week="older"${STATE.coverageWeekOffset >= selectedRange.maxOffset ? ' disabled' : ''}>‹ 上一周</button>
        <strong>${selectedRange.recent ? '最新 · ' : ''}${dayLabel(selectedRange.start)}–${dayLabel(selectedRange.end)}</strong>
        <button class="btn small" data-coverage-week="newer"${STATE.coverageWeekOffset === 0 ? ' disabled' : ''}>下一周 ›</button>
        <button class="btn small" data-coverage-week="latest"${STATE.coverageWeekOffset === 0 ? ' disabled' : ''}>最新</button>
      </div>`;
    }

    const query = (STATE.filters.coverageQ || '').trim().toLowerCase();
    const renderLanguage = (key, label) => {
      const dataset = languages[key];
      if (!dataset) return sectionHead(label, '没有可用摘要') + `<div class="card">${empty('尚未读取到该语言的覆盖率 artifact')}</div>`;
      const current = dataset.current || {};
      const baseline = dataset.baseline;
      const totals = current.totals || baseline?.totals || {};
      const kind = current.kind === 'authoritative' ? '权威完整结果' : current.kind === 'incremental' ? '增量估算' : '部分结果';
      const tone = current.kind === 'authoritative' ? 'good' : 'warn';
      const metricTiles = [
        { label: `${label} 行覆盖率`, value: pct(totals.lines?.percentage), tone: 'good', sub: `${n(totals.lines?.covered)} / ${n(totals.lines?.total)}` },
        { label: `${label} 分支覆盖率`, value: pct(totals.branches?.percentage), sub: `${n(totals.branches?.covered)} / ${n(totals.branches?.total)}` },
      ];
      if (key === 'node') metricTiles.push({ label: `${label} 函数覆盖率`, value: pct(totals.functions?.percentage), sub: `${n(totals.functions?.covered)} / ${n(totals.functions?.total)}` });
      let body = sectionHead(label, dataset.scope || dataset.source);
      if (current.kind !== 'authoritative') {
        body += `<div class="banner warn"><span class="icon">≈</span><div><div class="title">${esc(label)} 当前不是独立完整基线</div><div>${baseline ? `以 ${date(baseline.created_at)} 的完整结果为基线，叠加 ${(current.increments || []).length} 次 main 增量。` : '当前只拿到部分模块摘要；整仓结果会在完整运行后校准。'}</div></div></div>`;
      }
      body += tiles(metricTiles);
      const history = (dataset.history || []).filter((row) => row.totals?.lines?.percentage != null);
      body += `<div class="grid wide" style="margin-top:12px">
        ${card(`${label} 每日完整行覆盖率`, history.length ? coverageTrend(history, selectedRange?.start) : empty('下一次完整运行后会形成趋势'), { sub: `默认展示最新数据窗口；历史按自然周查看。每天取北京时间最后一个完整覆盖率结果：Nightly 须 UT、ST、Coverage 成功（不受 real E2E 影响），${line.default ? 'main push' : `${esc(line.ref)} push / 手动`} 须 CI 成功；不混入 PR 结果` })}
        ${card(`${label} 数据身份`, kv([
          ['当前', `${badge(kind, tone)} ${esc(dataset.source)}`],
          ['完整基线', baseline ? `${date(baseline.created_at)} · <code>${esc((baseline.sha || '').slice(0, 12))}</code>` : '尚无'],
          ['main 增量', `${n(current.increments?.length || 0)} 次`],
          ['路径数', n(current.groups?.length || baseline?.groups?.length)],
        ]))}
      </div>`;
      // Without per-file totals the tree stops at the summary's groups (directories).
      const sources = current.sources || [], groups = (current.groups || baseline?.groups || []).map((group) => ({ path: group.name, totals: group.totals, files: group.files }));
      const byFile = sources.length > 0, entries = byFile ? sources : groups;
      // One source for the whole tree: the newest result any path took its numbers from.
      const latest = (current.groups || []).reduce((a, g) => ((g.updated_at || '') > (a?.updated_at || '') ? g : a), null);
      const source = latest ? `最新数据：${date(latest.updated_at)}（${ago(latest.updated_at)}）· 提交 <code>${esc((latest.source_sha || '').slice(0, 10))}</code>` : '';
      const reach = byFile ? `${n(sources.length)} 个文件，逐层展开到文件` : `${n(groups.length)} 个覆盖率分组；源仓摘要暂无逐文件数据，只能展开到分组目录`;
      body += sectionHead(`${label} 目录覆盖率`, [reach, source].filter(Boolean).join(' · '));
      const sortSwitch = `<div class="seg cov-sort" role="group" aria-label="排序"><span class="seg-label">排序</span>${[['name', '按名称'], ['lines', '行覆盖率从低到高']].map(([v, l]) => `<button type="button" class="${STATE.covSort === v ? 'on' : ''}" data-cov-sort="${v}" aria-pressed="${STATE.covSort === v}">${l}</button>`).join('')}</div>`;
      body += `<div class="card"><div class="cov-tools"><label class="filter"><span>过滤路径</span><input type="search" data-filter="coverageQ" value="${esc(STATE.filters.coverageQ || '')}" placeholder="packages/schema 或 services/evolve"></label>${entries.length ? `${sortSwitch}<span class="grow"></span><button class="btn small" data-cov-expand="${key}">全部展开</button><button class="btn small" data-cov-collapse="${key}">全部收起</button>` : ''}</div>
        ${entries.length ? coverageTree(key, entries, query, { groups: !byFile }) : empty('当前覆盖率摘要没有路径数据。')}</div>`;
      const prs = (dataset.pull_requests || []).map((row) => ({
        ...row,
        base_branch: row.base_branch || prTargetByNumber.get(Number(row.number)),
        lines_pct: row.totals?.lines?.percentage,
        group_names: (row.groups || []).map((group) => group.name).join(', '),
      }));
      body += sectionHead(`${label} 最近 PR 覆盖率`, `目标为 ${esc(line.ref)} 的 PR 的 UT/ST 门禁实测范围；不会更新该分支当前覆盖率`);
      body += `<div class="card">${table(`cov-prs-${key}`, [
        { key: 'number', label: 'PR', render: (row) => link(`${STATE.snap.repo_url}/pull/${row.number}`, `#${row.number}`) },
        { key: 'branch', label: '来源分支', render: (row) => `<code>${esc(row.branch || '—')}</code>` },
        { key: 'base_branch', label: '目标分支', render: (row) => `<code>${esc(row.base_branch || '—')}</code>` },
        { key: 'lines_pct', label: '门禁实测行覆盖率', num: true, render: (row) => pct(row.lines_pct) },
        { key: 'group_names', label: '覆盖路径', render: (row) => `<span class="mono">${esc(row.group_names)}</span>` },
        { key: 'created_at', label: '时间', render: (row) => ago(row.created_at) },
      ], prs, { limit: 10, emptyText: '还没有 PR 覆盖率摘要' })}</div>`;
      return body;
    };
    html += renderLanguage('node', 'Node.js');
    html += renderLanguage('python', 'Python');
    return html;
  }

  // ------------------------------------------------------------ shell
  const activeTab = () => {
    const requested = location.hash.slice(1);
    const known = [...document.querySelectorAll('#tabs [data-tab]')].some(tab => tab.dataset.tab === requested);
    if (known) return requested;
    if (requested) history.replaceState(history.state, '', location.pathname + location.search + '#overview');
    return 'overview';
  };

  function renderShell() {
    const snap=STATE.snap, btn=$('#refresh-btn'), banner=$('#global-banner');
    btn.disabled=!!STATE.status?.refreshing;
    btn.textContent=btn.disabled?'读取中…':'刷新视图';
    if(snap){
      $('#repo-link').textContent=snap.repo;$('#repo-link').href=snap.repo_url;
      const label=snap.deployment?.label;
      $('.brand-title').textContent=label ? label+' · GitHub 状态看板' : 'GitHub 状态看板';
      document.title=snap.repo+' · '+$('.brand-title').textContent;
      $('#meta').textContent=date(snap.generated_at);
      $('#meta').dateTime=snap.generated_at;
      $('#meta').title='按浏览器时区显示';
      $('#repo-link').title=snap.repo;
    }
    // A quiet collection keeps the snapshot's time, a new UTC day rebuilds it, and the bot collects at
    // least every eight hours: an older snapshot means collection has stopped.
    const stale=snap && Date.now()-new Date(snap.generated_at)>36*3600000;
    const message=STATE.clientError || [...(snap?.notices||[]).map(n=>n.message).filter(message=>message !== '部分补充信息不可读取，请以 GitHub 原页面为准。'), ...(stale?['快照超过 36 小时未更新，采集可能已停止；当前显示最后一次发布的数据。']:[])].join(' ');
    banner.className='banner '+(message?'warn':'hidden');banner.textContent=message;
    document.querySelectorAll('#tabs a').forEach(a=>{
      const active=a.dataset.tab===STATE.tab;a.classList.toggle('active',active);
      if(active)a.setAttribute('aria-current','page');else a.removeAttribute('aria-current');
    });
  }

  function renderTabs() {
    const snap = STATE.snap;
    const render = (id, fn) => { const el = $(`#tab-${id}`); if (el) el.innerHTML = fn(); };
    if (!snap) {
      ['overview', 'issues', 'prs', 'ci', 'tests', 'perf', 'coverage'].forEach((id) => render(id, () => `<div class="skeleton">${STATE.status?.refreshing ? '<span class="spinner"></span>采集中…' : '暂无数据'}</div>`));
      return;
    }
    document.querySelectorAll('.tab').forEach((t) => t.classList.toggle('active', t.id === `tab-${STATE.tab}`));
    // One tab's render bug must not blank the others: each tab is isolated and shows its own error.
    const safe = (id, fn) => { try { render(id, fn); } catch (err) { console.error(err); render(id, () => `<div class="banner error"><span class="icon">⛔</span><div><div class="title">该标签页渲染出错</div><div class="mono">${esc(err && err.stack ? err.stack.split('\n').slice(0, 2).join(' | ') : String(err))}</div><div class="hint">其他标签页不受影响；请把这行反馈给维护者。</div></div></div>`); } };
    const keep = lanePositions();
    safe('overview', () => renderOverview(snap));
    safe('issues', () => renderIssues(snap.sections.issues));
    safe('prs', () => renderPRs(snap.sections.prs));
    const line = currentLine(snap);
    safe('ci', () => lineBar(snap) + renderCI(lineSection(snap, 'ci'), line));
    safe('tests', () => lineBar(snap) + renderTests(lineSection(snap, 'tests'), line));
    // The performance watchdog only runs on the default branch, so its panel has one section.
    safe('perf', () => renderPerf(snap.sections.perf));
    safe('coverage', () => lineBar(snap) + renderCoverage(lineSection(snap, 'tests'), line));
    pinLanes(keep);
    try { if (window.GSBBoard) window.GSBBoard.onSnapshot(snap); } catch (err) { console.error(err); }
    mountBoard();
    drawTrends();
    if (returnFocus.pending && STATE.tab === 'tests') {
      const target = [...document.querySelectorAll('#tab-tests [data-real-case]')]
        .find((item) => item.dataset.realCase === returnFocus.caseName);
      if (target) {
        returnFocus.pending = false;
        requestAnimationFrame(() => {
          target.scrollIntoView({ block: 'center' });
          const url = new URL(location.href);
          url.searchParams.delete('returnLine');
          url.searchParams.delete('returnCase');
          history.replaceState(history.state, '', url);
        });
      }
    }
  }

  function renderAll() { renderShell(); renderTabs(); }

  // ------------------------------------------------------------ data flow
  // Every request has a hard timeout and every code path ends in schedulePoll(), so a hung
  // request, a proxy that drops a response, or a render exception can never freeze the page
  // in the "采集中" state: the worst case is a visible error banner plus a retry a few seconds later.
  const FETCH_TIMEOUT_MS = 20000;
  async function fetchJson(url, opts = {}) {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), FETCH_TIMEOUT_MS);
    try {
      const res = await fetch(url, { cache: 'no-store', ...opts, signal: ctrl.signal });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      return await res.json();
    } finally {
      clearTimeout(timer);
    }
  }
  async function load() {
    try {
      const doc = await fetchJson('./data/snapshot.json?ts='+Date.now());
      if(!doc.sections || !doc.board)throw new Error('快照格式尚未更新，请稍后刷新');
      STATE.snap=doc;STATE.status={refreshing:false};
      if ((returnFocus.pending || returnFocus.e2ePending) && (doc.lines || []).some((line) => line.key === returnFocus.line)) STATE.line = returnFocus.line;
      window.GSBLocalBoard?.setSnapshot(doc);
      STATE.clientError = null;
      // Run records are optional: a missing index only hides that section.
       STATE.e2e = doc.sections?.tests?.data?.ppma_e2e ? null : await fetchJson('./data/e2e/index.json?ts='+Date.now()).catch(() => null);
      STATE.e2eErrors.clear();
    } catch (err) {
      STATE.clientError = err.name === 'AbortError'
        ? `读取静态快照超时（${FETCH_TIMEOUT_MS / 1000} 秒），已保留当前数据`
        : `无法读取快照：${err.message}，已保留当前数据`;
      STATE.status = { ...(STATE.status || {}), refreshing: false };
    }
    try {
      renderAll();
      await loadE2EHistory();
    } catch (err) {
      showRenderError(err);
    }
    schedulePoll();
  }
  function schedulePoll() {
    clearTimeout(STATE.pollTimer);
    const st = STATE.status || {};
    // Quick retry after a client-side failure; 3s while a refresh runs; otherwise 60s to pick up auto refreshes.
    const delay = STATE.clientError ? 5000 : st.refreshing ? 3000 : 60000;
    STATE.pollTimer = setTimeout(load, delay);
  }
  async function refresh() {
    if(STATE.status?.refreshing)return;
    STATE.status={refreshing:true};renderShell();
    await load();
  }
  function showRenderError(err) {
    const banner = $('#global-banner');
    const where = err && err.stack ? esc(err.stack.split('\n').slice(0, 3).join(' | ')) : esc(String(err));
    banner.className = 'banner error';
    banner.innerHTML = `<span class="icon">⛔</span><div><div class="title">页面渲染出错：数据已经拿到，但前端脚本在渲染时抛出异常</div><div class="mono">${where}</div><div class="hint">请把上面这行反馈给维护者；轮询仍在继续，点击「刷新」可重试。</div></div>`;
    console.error(err);
  }
  // ------------------------------------------------------------ events
  $('#tab-tests').addEventListener('input', (ev) => {
    const el = ev.target.closest('[data-e2e-filter]');
    if (!el) return;
    STATE.e2eFilter[el.dataset.e2eFilter] = el.value;
    renderE2EHistory();
  });
  document.addEventListener('click', (ev) => {
    const category = ev.target.closest('[data-e2e-category]');
    if (category) {
      const open = category.getAttribute('aria-expanded') !== 'true';
      const slice = category.dataset.e2eCategory;
      if (open) STATE.e2eCollapsed.delete(slice); else STATE.e2eCollapsed.add(slice);
      category.setAttribute('aria-expanded', String(open));
      document.getElementById(category.getAttribute('aria-controls')).hidden = !open;
      return;
    }
    const coverageWeekButton = ev.target.closest('[data-coverage-week]');
    if (coverageWeekButton && !coverageWeekButton.disabled) {
      const direction = coverageWeekButton.dataset.coverageWeek;
      if (direction === 'older') STATE.coverageWeekOffset += 1;
      if (direction === 'newer') STATE.coverageWeekOffset = Math.max(0, STATE.coverageWeekOffset - 1);
      if (direction === 'latest') STATE.coverageWeekOffset = 0;
      renderTabs();
      return;
    }
    const th = ev.target.closest('th.sortable[data-table]');
    if (th) {
      const id = th.dataset.table, key = th.dataset.key;
      const cur = STATE.sort[id];
      STATE.sort[id] = cur && cur.key === key ? { key, dir: cur.dir === 'asc' ? 'desc' : 'asc' } : { key, dir: 'desc' };
      renderTabs();
      return;
    }
    const view = ev.target.closest('[data-work-view] button');
    if (view) {
      const tab = view.closest('[data-work-view]').dataset.workView;
      STATE.views[tab] = view.dataset.val;
      try { localStorage.setItem(VIEW_KEY, JSON.stringify(STATE.views)); } catch (e) { /* private mode */ }
      renderTabs();
      return;
    }
    const age = ev.target.closest('[data-age-tab]');
    if (age) {
      const tab = age.dataset.ageTab, prev = STATE.ageFilter[tab];
      const next = 'ageClear' in age.dataset ? null : Number(age.dataset.ageFilter);
      const value = prev === next ? null : next;
      setAgeFilter(tab, value, value ?? prev);
      return;
    }
    const lineButton = ev.target.closest('[data-line]');
    if (lineButton) {
      STATE.line = lineButton.dataset.line;
      // Branch filters and coverage weeks belong to the line that was shown.
      STATE.filters.runBranch = '';
      STATE.coverageWeekOffset = 0;
      try { localStorage.setItem(LINE_KEY, STATE.line); } catch (e) { /* private mode */ }
      renderTabs();
      loadE2EHistory();
      return;
    }
    const covSort = ev.target.closest('[data-cov-sort]');
    if (covSort) {
      STATE.covSort = covSort.dataset.covSort;
      try { localStorage.setItem(COV_SORT_KEY, STATE.covSort); } catch (e) { /* private mode */ }
      renderTabs();
      return;
    }
    const tree = ev.target.closest('[data-cov-expand], [data-cov-collapse]');
    if (tree) {
      const language = tree.dataset.covExpand || tree.dataset.covCollapse, open = !!tree.dataset.covExpand;
      document.querySelectorAll(`.cov-tree[data-language="${language}"] .cov-dir`).forEach((dir) => { dir.open = open; });
      return;
    }
    const act = ev.target.closest('[data-action="refresh"]');
    if (act) { ev.preventDefault(); refresh(); }
  });
  document.addEventListener('input', (ev) => {
    const el = ev.target.closest('[data-filter]');
    if (!el) return;
    STATE.filters[el.dataset.filter] = el.value;
    const focusSel = `[data-filter="${el.dataset.filter}"]`;
    const pos = el.selectionStart;
    renderTabs();
    const again = document.querySelector(focusSel);
    if (again && again.tagName === 'INPUT') { again.focus(); try { again.setSelectionRange(pos, pos); } catch (e) { /* select elements */ } }
  });
  $('#refresh-btn').addEventListener('click', refresh);
  // Browsers throttle timers in background tabs; re-sync as soon as the tab is visible again.
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') { clearTimeout(STATE.pollTimer); load(); } });
  window.addEventListener('hashchange', () => { STATE.tab = activeTab(); renderShell(); mountBoard(); document.querySelectorAll('.tab').forEach((t) => t.classList.toggle('active', t.id === `tab-${STATE.tab}`)); pinLanes(); drawTrends(); loadE2EHistory(); });
  // Tooltip layer: any element with data-tip.
  const tipEl = $('#tooltip');
  // Beside an element (for keyboard focus); a trend chart anchors it to its crosshair instead.
  function showTip(el) {
    if (!el.dataset.tip) return;
    tipEl.textContent = el.dataset.tip;
    tipEl.classList.remove('hidden');
    const cross = el.closest('svg')?.querySelector('.trend-cross.on'), box = (cross || el).getBoundingClientRect();
    tipEl.style.left = `${Math.max(8, Math.min(box.right + 8, window.innerWidth - tipEl.offsetWidth - 8))}px`;
    tipEl.style.top = `${Math.max(8, Math.min((cross ? box.top : box.bottom) + 6, window.innerHeight - tipEl.offsetHeight - 8))}px`;
  }
  document.addEventListener('mousemove', (ev) => {
    const el = ev.target.closest('[data-tip]');
    if (!el) { tipEl.classList.add('hidden'); return; }
    tipEl.textContent = el.dataset.tip;
    tipEl.classList.remove('hidden');
    const x = Math.min(ev.clientX + 14, window.innerWidth - tipEl.offsetWidth - 8);
    const y = Math.min(ev.clientY + 14, window.innerHeight - tipEl.offsetHeight - 8);
    tipEl.style.left = `${x}px`; tipEl.style.top = `${y}px`;
  });
  // Keyboard focus shows the same details beside the focused mark.
  document.addEventListener('focusin', (ev) => {
    const el = ev.target.closest?.('[data-tip]');
    if (el) showTip(el);
  });
  document.addEventListener('focusout', () => tipEl.classList.add('hidden'));
  document.addEventListener('scroll', (ev) => {
    const el = ev.target;
    if (el.classList?.contains('ci-lanes-scroll')) el.dataset.away = el.scrollLeft + el.clientWidth < el.scrollWidth - 2 ? '1' : '';
  }, true);
  let trendResize = null;
  window.addEventListener('resize', () => { pinLanes(); clearTimeout(trendResize); trendResize = setTimeout(drawTrends, 150); });
  // Trend controls: range presets, custom dates and series toggles redraw only that chart.
  document.addEventListener('click', (ev) => {
    const control = ev.target.closest('[data-trend-kind] button');
    if (!control) return;
    const kind = control.closest('[data-trend-kind]').dataset.trendKind, view = STATE.trend[kind];
    if (control.dataset.trendRange) { const range = control.dataset.trendRange; view.range = range === 'all' ? 'all' : Number(range); }
    if (control.dataset.trendSeries) { const key = control.dataset.trendSeries; if (view.hidden.has(key)) view.hidden.delete(key); else view.hidden.add(key); }
    drawTrend(kind);
    document.querySelector(`[data-trend-kind="${kind}"] [data-trend-${control.dataset.trendRange ? 'range' : 'series'}="${control.dataset.trendRange || control.dataset.trendSeries}"]`)?.focus();
  });
  document.addEventListener('change', (ev) => {
    const input = ev.target.closest('[data-trend-from], [data-trend-to]');
    if (!input || !input.value) return;
    const kind = input.closest('[data-trend-kind]').dataset.trendKind, box = input.closest('[data-trend-kind]');
    Object.assign(STATE.trend[kind], { range: 'custom', from: box.querySelector('[data-trend-from]').value, to: box.querySelector('[data-trend-to]').value });
    drawTrend(kind);
  });
  // SVG sectors are not native buttons: activate them with Enter / Space like the legend buttons.
  document.addEventListener('keydown', (ev) => {
    if (ev.key !== 'Enter' && ev.key !== ' ') return;
    const sector = ev.target.closest?.('.age-sector[data-age-tab]');
    if (!sector) return;
    ev.preventDefault();
    sector.dispatchEvent(new MouseEvent('click', { bubbles: true }));
  });
  // Remember expanded coverage directories across the periodic refresh.
  document.addEventListener('toggle', (ev) => {
    const dir = ev.target;
    if (!dir.matches?.('.cov-dir')) return;
    if (dir.open) STATE.covOpen.add(dir.dataset.covPath); else STATE.covOpen.delete(dir.dataset.covPath);
  }, true);

  // Shared helpers for the board module (static/board.js).
  window.GSB = { esc, ago, days, date, n, badge, labelChips, link, codeify, conclusionBadge, tip, empty, kv, CONCLUSION_NAME, refresh, snapshot:()=>STATE.snap, ageBucketOf, AGE_BUCKETS, ageFilter:()=>STATE.ageFilter, setAgeFilter };
  STATE.tab = activeTab();
  load();
})();

