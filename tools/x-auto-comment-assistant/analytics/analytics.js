(() => {
  const SAVED_ANALYSES_KEY = "savedReplyAnalyses";
  const COLORS = {
    replies: "#2563eb",
    posts: "#dc2626",
    grid: "#e2e8f0"
  };
  const METRICS = {
    likeCount: "\u70b9\u8d5e",
    replyCount: "\u8bc4\u8bba",
    repostCount: "\u8f6c\u53d1",
    viewCount: "\u67e5\u770b"
  };
  const TEXT = {
    loading: "\u6b63\u5728\u8bfb\u53d6\u672c\u5730\u5206\u6790\u6570\u636e...",
    noTimedData: "\u6682\u65e0\u5e26\u53d1\u5e03\u65f6\u95f4\u7684\u6570\u636e",
    noDailyData: "\u6682\u65e0\u6309\u5929\u6570\u636e",
    noData: "\u6682\u65e0\u6570\u636e\u3002\u8bf7\u5148\u5728\u63d2\u4ef6\u4e2d\u6267\u884c\u4e00\u6b21\u201c\u5206\u6790\u56de\u590d\u201d\u548c\u201c\u5206\u6790\u4e3b\u8d34\u201d\u3002",
    onlyPosts: "\u5df2\u8bfb\u53d6\u4e3b\u8d34\u6570\u636e\uff1b\u6682\u65e0\u6700\u8fd1\u4e00\u6b21\u56de\u590d\u5206\u6790\u3002",
    onlyReplies: "\u5df2\u8bfb\u53d6\u56de\u590d\u6570\u636e\uff1b\u6682\u65e0\u6700\u8fd1\u4e00\u6b21\u4e3b\u8d34\u5206\u6790\u3002",
    loaded: "\u5df2\u8bfb\u53d6\u6700\u8fd1\u4e00\u6b21\u56de\u590d\u548c\u4e3b\u8d34\u5206\u6790\u3002",
    recentAnalysis: "\u6700\u8fd1\u5206\u6790\uff1a",
    defaultSubtitle: "\u8bfb\u53d6\u6700\u8fd1\u4e00\u6b21\u5206\u6790\u56de\u590d\u548c\u5206\u6790\u4e3b\u8d34\u7ed3\u679c",
    replies: "\u56de\u590d",
    posts: "\u4e3b\u8d34",
    totalInteraction: "\u603b\u4e92\u52a8 "
  };

  let latestAnalyses = { replies: null, posts: null };

  const el = {
    subtitle: document.getElementById("subtitle"),
    status: document.getElementById("status"),
    refresh: document.getElementById("refreshButton"),
    metricSelect: document.getElementById("metricSelect"),
    rangeSelect: document.getElementById("rangeSelect"),
    startDate: document.getElementById("startDate"),
    endDate: document.getElementById("endDate"),
    startDateWrap: document.getElementById("startDateWrap"),
    endDateWrap: document.getElementById("endDateWrap"),
    replyTotal: document.getElementById("replyTotal"),
    postTotal: document.getElementById("postTotal"),
    replyLatest: document.getElementById("replyLatest"),
    postLatest: document.getElementById("postLatest"),
    replyMetricLabel: document.getElementById("replyMetricLabel"),
    postMetricLabel: document.getElementById("postMetricLabel"),
    replyMetricTotal: document.getElementById("replyMetricTotal"),
    postMetricTotal: document.getElementById("postMetricTotal"),
    replyEngagement: document.getElementById("replyEngagement"),
    postEngagement: document.getElementById("postEngagement"),
    dailyChartTitle: document.getElementById("dailyChartTitle"),
    cumulativeChartTitle: document.getElementById("cumulativeChartTitle"),
    tableHint: document.getElementById("tableHint"),
    replyDailyHeader: document.getElementById("replyDailyHeader"),
    replyTotalHeader: document.getElementById("replyTotalHeader"),
    postDailyHeader: document.getElementById("postDailyHeader"),
    postTotalHeader: document.getElementById("postTotalHeader"),
    dailyChart: document.getElementById("dailyChart"),
    cumulativeChart: document.getElementById("cumulativeChart"),
    dailyTable: document.getElementById("dailyTable")
  };

  function selectedMetric() {
    return el.metricSelect.value || "viewCount";
  }

  function selectedRange() {
    return el.rangeSelect.value || "all";
  }

  function metricLabel(metric) {
    return METRICS[metric] || METRICS.viewCount;
  }

  function formatCount(value) {
    const n = Number(value || 0);
    if (n >= 1e6) return (n / 1e6).toFixed(1) + "M";
    if (n >= 1e3) return (n / 1e3).toFixed(1) + "K";
    return String(n);
  }

  function formatDate(value) {
    if (!value) return "";
    const date = new Date(value);
    if (!Number.isFinite(date.getTime())) return "";
    return date.toISOString().slice(0, 10);
  }

  function parseDay(day) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(day || "")) return null;
    const date = new Date(day + "T00:00:00.000Z");
    return Number.isFinite(date.getTime()) ? date : null;
  }

  function shiftDay(day, offset) {
    const date = parseDay(day);
    if (!date) return "";
    date.setUTCDate(date.getUTCDate() + offset);
    return date.toISOString().slice(0, 10);
  }

  function compareDay(a, b) {
    return String(a || "").localeCompare(String(b || ""));
  }

  function itemDay(item) {
    return formatDate(item && item.timestamp);
  }

  function escapeHtml(value) {
    return String(value || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#039;");
  }

  function normalizeAnalysis(entry) {
    const stats = entry && entry.stats || entry || {};
    const items = stats.allReplies || stats.sortedReplies || stats.topReplies || [];
    return {
      timestamp: entry && entry.timestamp || stats.analyzedAt || "",
      stats,
      items: Array.isArray(items) ? items : []
    };
  }

  function findLatestAnalyses(saved) {
    const analyses = (saved || []).map(normalizeAnalysis);
    return {
      replies: analyses.find((item) => (item.stats.analysisKind || "replies") !== "posts"),
      posts: analyses.find((item) => item.stats.analysisKind === "posts")
    };
  }

  function metricValue(item, key) {
    return Number(item && item[key] || 0);
  }

  function metricSum(items, key) {
    return items.reduce((sum, item) => sum + metricValue(item, key), 0);
  }

  function engagementSum(items) {
    return items.reduce((sum, item) =>
      sum + metricValue(item, "likeCount") + metricValue(item, "repostCount") + metricValue(item, "replyCount"),
    0);
  }

  function groupMetricByDay(items, metric) {
    const counts = new Map();
    for (const item of items) {
      const day = formatDate(item && item.timestamp);
      if (!day) continue;
      counts.set(day, (counts.get(day) || 0) + metricValue(item, metric));
    }
    return counts;
  }

  function countByDay(items) {
    const counts = new Map();
    for (const item of items) {
      const day = formatDate(item && item.timestamp);
      if (!day) continue;
      counts.set(day, (counts.get(day) || 0) + 1);
    }
    return counts;
  }

  function getDateSpan(items) {
    const days = items.map(itemDay).filter(Boolean).sort();
    if (!days.length) return { start: "", end: "" };
    return { start: days[0], end: days[days.length - 1] };
  }

  function listDays(start, end) {
    const startDate = parseDay(start);
    const endDate = parseDay(end);
    if (!startDate || !endDate || compareDay(start, end) > 0) return [];

    const days = [];
    const cursor = new Date(startDate.getTime());
    while (cursor.getTime() <= endDate.getTime()) {
      days.push(cursor.toISOString().slice(0, 10));
      cursor.setUTCDate(cursor.getUTCDate() + 1);
    }
    return days;
  }

  function getActiveRangeBounds(items) {
    const range = selectedRange();
    if (range === "all") return { active: false, start: "", end: "" };

    if (range === "custom") {
      let start = el.startDate.value || "";
      let end = el.endDate.value || "";
      if (start && !parseDay(start)) start = "";
      if (end && !parseDay(end)) end = "";
      if (start && end && compareDay(start, end) > 0) {
        const nextStart = end;
        end = start;
        start = nextStart;
      }
      return { active: true, start, end };
    }

    const span = getDateSpan(items);
    if (!span.end) return { active: true, start: "", end: "" };
    const days = range === "30d" ? 30 : 7;
    return {
      active: true,
      start: shiftDay(span.end, -(days - 1)),
      end: span.end
    };
  }

  function filterItemsByRange(items, bounds) {
    if (!bounds.active) return items;
    if (!bounds.start && !bounds.end) return [];

    return items.filter((item) => {
      const day = itemDay(item);
      if (!day) return false;
      if (bounds.start && compareDay(day, bounds.start) < 0) return false;
      if (bounds.end && compareDay(day, bounds.end) > 0) return false;
      return true;
    });
  }

  function syncCustomDateVisibility() {
    const showCustom = selectedRange() === "custom";
    el.startDateWrap.classList.toggle("is-hidden", !showCustom);
    el.endDateWrap.classList.toggle("is-hidden", !showCustom);
    el.startDate.disabled = !showCustom;
    el.endDate.disabled = !showCustom;
  }

  function buildSeries(replyItems, postItems, metric, bounds) {
    const replyDaily = groupMetricByDay(replyItems, metric);
    const postDaily = groupMetricByDay(postItems, metric);
    const replyCounts = countByDay(replyItems);
    const postCounts = countByDay(postItems);
    const dataSpan = getDateSpan([...replyItems, ...postItems]);
    const start = bounds && bounds.start || dataSpan.start;
    const end = bounds && bounds.end || dataSpan.end;
    const days = listDays(start, end);
    let replyTotal = 0;
    let postTotal = 0;

    return days.map((day) => {
      const replyNew = replyDaily.get(day) || 0;
      const postNew = postDaily.get(day) || 0;
      const replyCount = replyCounts.get(day) || 0;
      const postCount = postCounts.get(day) || 0;
      replyTotal += replyNew;
      postTotal += postNew;
      return { day, replyNew, postNew, replyTotal, postTotal, replyCount, postCount };
    });
  }

  function linePath(points, key, bounds, maxValue) {
    if (!points.length) return "";
    const denomX = Math.max(1, points.length - 1);
    const denomY = Math.max(1, maxValue);
    return points.map((point, index) => {
      const x = bounds.left + (index / denomX) * bounds.width;
      const y = bounds.top + bounds.height - (Number(point[key] || 0) / denomY) * bounds.height;
      return (index === 0 ? "M" : "L") + x.toFixed(2) + " " + y.toFixed(2);
    }).join(" ");
  }

  function renderChart(container, rows, config) {
    if (!rows.length) {
      container.innerHTML = '<div class="empty">' + TEXT.noTimedData + '</div>';
      return;
    }

    const width = 980;
    const height = 320;
    const bounds = { left: 54, top: 18, width: 884, height: 238 };
    const maxValue = Math.max(1, ...rows.flatMap((row) => config.lines.map((line) => Number(row[line.key] || 0))));
    const yTicks = 4;
    const xStep = Math.max(1, Math.floor(rows.length / 6));
    const grid = [];

    for (let i = 0; i <= yTicks; i++) {
      const value = Math.round((maxValue / yTicks) * i);
      const y = bounds.top + bounds.height - (i / yTicks) * bounds.height;
      grid.push('<line x1="' + bounds.left + '" y1="' + y + '" x2="' + (bounds.left + bounds.width) + '" y2="' + y + '" stroke="' + COLORS.grid + '"></line>');
      grid.push('<text class="axis-text" x="8" y="' + (y + 4) + '">' + formatCount(value) + '</text>');
    }

    const xLabels = rows.map((row, index) => {
      if (index % xStep !== 0 && index !== rows.length - 1) return "";
      const x = bounds.left + (index / Math.max(1, rows.length - 1)) * bounds.width;
      return '<text class="axis-text" x="' + x.toFixed(2) + '" y="292" text-anchor="middle">' + escapeHtml(row.day.slice(5)) + '</text>';
    }).join("");

    const paths = config.lines.map((line) =>
      '<path d="' + linePath(rows, line.key, bounds, maxValue) + '" fill="none" stroke="' + line.color + '" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"></path>'
    ).join("");

    const dots = config.lines.map((line) => rows.map((row, index) => {
      const x = bounds.left + (index / Math.max(1, rows.length - 1)) * bounds.width;
      const y = bounds.top + bounds.height - (Number(row[line.key] || 0) / Math.max(1, maxValue)) * bounds.height;
      const countLabel = line.kind === "posts" ? TEXT.posts : TEXT.replies;
      const countValue = line.kind === "posts" ? row.postCount : row.replyCount;
      return '<circle cx="' + x.toFixed(2) + '" cy="' + y.toFixed(2) + '" r="3" fill="' + line.color + '"><title>' + escapeHtml(row.day + " " + line.label + ": " + formatCount(row[line.key]) + " / " + countLabel + "\u6761\u6570: " + formatCount(countValue)) + '</title></circle>';
    }).join("")).join("");

    const legend = '<div class="legend">' + config.lines.map((line) =>
      '<span class="legend-item"><span class="legend-swatch" style="background:' + line.color + '"></span>' + escapeHtml(line.label) + '</span>'
    ).join("") + '</div>';

    container.innerHTML =
      '<svg viewBox="0 0 ' + width + ' ' + height + '" role="img" aria-label="' + escapeHtml(config.title) + '">' +
      grid.join("") +
      '<line x1="' + bounds.left + '" y1="' + (bounds.top + bounds.height) + '" x2="' + (bounds.left + bounds.width) + '" y2="' + (bounds.top + bounds.height) + '" stroke="#94a3b8"></line>' +
      '<line x1="' + bounds.left + '" y1="' + bounds.top + '" x2="' + bounds.left + '" y2="' + (bounds.top + bounds.height) + '" stroke="#94a3b8"></line>' +
      paths +
      dots +
      xLabels +
      '</svg>' +
      legend;
  }

  function renderTable(rows) {
    if (!rows.length) {
      el.dailyTable.innerHTML = '<tr><td colspan="7">' + TEXT.noDailyData + '</td></tr>';
      return;
    }

    el.dailyTable.innerHTML = rows.map((row) =>
      '<tr>' +
      '<td>' + escapeHtml(row.day) + '</td>' +
      '<td>' + formatCount(row.replyCount) + '</td>' +
      '<td>' + formatCount(row.replyNew) + '</td>' +
      '<td>' + formatCount(row.replyTotal) + '</td>' +
      '<td>' + formatCount(row.postCount) + '</td>' +
      '<td>' + formatCount(row.postNew) + '</td>' +
      '<td>' + formatCount(row.postTotal) + '</td>' +
      '</tr>'
    ).join("");
  }

  function renderText(metric) {
    const label = metricLabel(metric);
    el.dailyChartTitle.textContent = "\u6309\u5929\u65b0\u589e" + label;
    el.cumulativeChartTitle.textContent = "\u7d2f\u8ba1" + label + "\u603b\u91cf";
    el.tableHint.textContent = "\u56de\u590d\u548c\u4e3b\u8d34\u6309\u65e5\u671f\u5bf9\u9f50\u5c55\u793a" + label + "\u6570\u636e";
    el.replyMetricLabel.textContent = "\u56de\u590d\u603b" + label;
    el.postMetricLabel.textContent = "\u4e3b\u8d34\u603b" + label;
    el.replyDailyHeader.textContent = "\u56de\u590d\u65b0\u589e" + label;
    el.replyTotalHeader.textContent = "\u56de\u590d\u7d2f\u8ba1" + label;
    el.postDailyHeader.textContent = "\u4e3b\u8d34\u65b0\u589e" + label;
    el.postTotalHeader.textContent = "\u4e3b\u8d34\u7d2f\u8ba1" + label;
  }

  function renderSummary(replyAnalysis, postAnalysis, replyItems, postItems, rows, metric) {
    const latest = rows[rows.length - 1] || { replyNew: 0, postNew: 0 };
    const label = metricLabel(metric);

    el.replyTotal.textContent = formatCount(replyItems.length);
    el.postTotal.textContent = formatCount(postItems.length);
    el.replyLatest.textContent = "\u6700\u8fd1\u65b0\u589e" + label + " " + formatCount(latest.replyNew);
    el.postLatest.textContent = "\u6700\u8fd1\u65b0\u589e" + label + " " + formatCount(latest.postNew);
    el.replyMetricTotal.textContent = formatCount(metricSum(replyItems, metric));
    el.postMetricTotal.textContent = formatCount(metricSum(postItems, metric));
    el.replyEngagement.textContent = TEXT.totalInteraction + formatCount(engagementSum(replyItems));
    el.postEngagement.textContent = TEXT.totalInteraction + formatCount(engagementSum(postItems));

    const parts = [];
    if (replyAnalysis && replyAnalysis.timestamp) parts.push(TEXT.replies + " " + formatDate(replyAnalysis.timestamp));
    if (postAnalysis && postAnalysis.timestamp) parts.push(TEXT.posts + " " + formatDate(postAnalysis.timestamp));
    el.subtitle.textContent = parts.length ? TEXT.recentAnalysis + parts.join(" / ") : TEXT.defaultSubtitle;
  }

  function renderDashboard() {
    const metric = selectedMetric();
    const rawReplyItems = latestAnalyses.replies ? latestAnalyses.replies.items : [];
    const rawPostItems = latestAnalyses.posts ? latestAnalyses.posts.items : [];
    const bounds = getActiveRangeBounds([...rawReplyItems, ...rawPostItems]);
    const replyItems = filterItemsByRange(rawReplyItems, bounds);
    const postItems = filterItemsByRange(rawPostItems, bounds);
    const rows = buildSeries(replyItems, postItems, metric, bounds);
    const label = metricLabel(metric);

    renderText(metric);
    renderSummary(latestAnalyses.replies, latestAnalyses.posts, replyItems, postItems, rows, metric);
    renderChart(el.dailyChart, rows, {
      title: "\u6309\u5929\u65b0\u589e" + label,
      lines: [
        { key: "replyNew", kind: "replies", label: "\u56de\u590d\u65b0\u589e" + label, color: COLORS.replies },
        { key: "postNew", kind: "posts", label: "\u4e3b\u8d34\u65b0\u589e" + label, color: COLORS.posts }
      ]
    });
    renderChart(el.cumulativeChart, rows, {
      title: "\u7d2f\u8ba1" + label + "\u603b\u91cf",
      lines: [
        { key: "replyTotal", kind: "replies", label: "\u56de\u590d\u7d2f\u8ba1" + label, color: COLORS.replies },
        { key: "postTotal", kind: "posts", label: "\u4e3b\u8d34\u7d2f\u8ba1" + label, color: COLORS.posts }
      ]
    });
    renderTable(rows);
  }

  async function loadData() {
    el.status.textContent = TEXT.loading;
    const stored = await chrome.storage.local.get({ [SAVED_ANALYSES_KEY]: [] });
    latestAnalyses = findLatestAnalyses(stored[SAVED_ANALYSES_KEY] || []);
    renderDashboard();

    if (!latestAnalyses.replies && !latestAnalyses.posts) {
      el.status.textContent = TEXT.noData;
    } else if (!latestAnalyses.replies) {
      el.status.textContent = TEXT.onlyPosts;
    } else if (!latestAnalyses.posts) {
      el.status.textContent = TEXT.onlyReplies;
    } else {
      el.status.textContent = TEXT.loaded;
    }
  }

  el.refresh.addEventListener("click", loadData);
  el.metricSelect.addEventListener("change", renderDashboard);
  el.rangeSelect.addEventListener("change", () => {
    syncCustomDateVisibility();
    renderDashboard();
  });
  el.startDate.addEventListener("change", renderDashboard);
  el.endDate.addEventListener("change", renderDashboard);
  document.addEventListener("DOMContentLoaded", loadData);
  syncCustomDateVisibility();
})();
