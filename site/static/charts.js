/* PerfRadar charts (Plotly). Shared by the web UI and the self-contained HTML report.
   A chart container: <div class="chart" data-chart='{...spec...}'></div> */
(function () {
  // Tokens are OKLCH, which Plotly cannot parse: paint the colour on a 1px canvas and read it back as rgba().
  var ctx = null, cache = {};
  function toRgb(value) {
    if (cache[value]) return cache[value];
    try {
      ctx = ctx || document.createElement("canvas").getContext("2d", { willReadFrequently: true });
      ctx.clearRect(0, 0, 1, 1);
      ctx.fillStyle = "rgba(0,0,0,0)";
      ctx.fillStyle = value;
      ctx.fillRect(0, 0, 1, 1);
      var d = ctx.getImageData(0, 0, 1, 1).data;
      cache[value] = "rgba(" + d[0] + "," + d[1] + "," + d[2] + "," + (d[3] / 255).toFixed(3) + ")";
    } catch (e) {
      cache[value] = value;
    }
    return cache[value];
  }

  function cssVar(name) {
    var v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    return v ? toRgb(v) : "rgb(136,136,136)";
  }

  function layoutBase(spec) {
    var text = cssVar("--text"), muted = cssVar("--muted"), grid = cssVar("--border");
    return {
      paper_bgcolor: "rgba(0,0,0,0)",
      plot_bgcolor: "rgba(0,0,0,0)",
      font: { color: text, size: 12, family: getComputedStyle(document.body).fontFamily },
      margin: { l: 56, r: 12, t: 12, b: 40 },
      legend: { orientation: "h", y: -0.16, font: { color: muted } },
      hovermode: "x unified",
      xaxis: { gridcolor: grid, zerolinecolor: grid, title: { text: spec.x_title || "Індекс вимірювання" } },
      yaxis: { gridcolor: grid, zerolinecolor: grid, title: { text: spec.y_title || "Значення" } },
    };
  }

  function seriesChart(el, spec) {
    var x = spec.values.map(function (_, i) { return i; });
    var hover = spec.revisions
      ? spec.values.map(function (v, i) { return "ревізія " + (spec.revisions[i] || "—"); })
      : null;
    var traces = [
      { x: x, y: spec.values, name: "Значення", mode: "lines+markers", type: "scatter",
        line: { color: cssVar("--chart-value"), width: 1.2 }, marker: { size: 3 },
        text: hover, hovertemplate: "%{y:.4g}<br>%{text}<extra></extra>", xaxis: "x", yaxis: "y" },
    ];
    if (spec.median) {
      traces.push({ x: x, y: spec.median, name: "Медіана базового вікна", mode: "lines",
        line: { color: cssVar("--chart-median"), width: 2, dash: "dot" }, connectgaps: false,
        hovertemplate: "%{y:.4g}<extra>медіана</extra>", xaxis: "x", yaxis: "y" });
    }
    var shapes = [], annotations = [];
    (spec.alerts || []).forEach(function (a, k) {
      [["tau", "--chart-tau", "τ̂"], ["t_alarm", "--chart-alarm", "t_alarm"]].forEach(function (d) {
        shapes.push({ type: "line", xref: "x", yref: "paper", x0: a[d[0]], x1: a[d[0]], y0: 0, y1: 1,
          line: { color: cssVar(d[1]), width: 1.5, dash: d[0] === "tau" ? "dash" : "solid" } });
      });
      annotations.push({ x: a.tau, y: 1, xref: "x", yref: "paper", yanchor: "bottom", showarrow: false,
        text: "τ̂" + (spec.alerts.length > 1 ? (k + 1) : ""), font: { color: cssVar("--chart-tau"), size: 11 } });
    });
    (spec.marks || []).forEach(function (m) {
      traces.push({ x: m.x, y: m.x.map(function (i) { return spec.values[i]; }), name: m.name,
        mode: "markers", marker: { symbol: m.symbol || "x", size: 9, color: m.color || cssVar("--accent") },
        xaxis: "x", yaxis: "y", hovertemplate: m.name + " @ %{x}<extra></extra>" });
    });
    var layout = layoutBase(spec);
    layout.shapes = shapes;
    layout.annotations = annotations;
    if (spec.s) {
      traces.push({ x: x, y: spec.s, name: "S_t (CUSUM)", mode: "lines",
        line: { color: cssVar("--chart-s"), width: 1.5 }, xaxis: "x", yaxis: "y2",
        hovertemplate: "S=%{y:.2f}<extra></extra>" });
      traces.push({ x: x, y: spec.h, name: "h_t (поріг)", mode: "lines",
        line: { color: cssVar("--chart-h"), width: 1.2, dash: "dash" }, xaxis: "x", yaxis: "y2",
        hovertemplate: "h=%{y:.2f}<extra></extra>" });
      layout.yaxis.domain = [0.38, 1];
      layout.xaxis.anchor = "y2";
      layout.yaxis2 = { domain: [0, 0.28], gridcolor: cssVar("--border"), title: { text: "S_t, h_t" }, rangemode: "tozero" };
      layout.margin.b = 64;
      layout.legend.y = -0.28;
    }
    Plotly.newPlot(el, traces, layout, { responsive: true, displaylogo: false,
      modeBarButtonsToRemove: ["lasso2d", "select2d"] });
  }

  function barChart(el, spec) {
    var traces = spec.series.map(function (s, i) {
      return { x: s.x, y: s.y, name: s.name, type: spec.type || "scatter", mode: "lines+markers" };
    });
    var layout = layoutBase(spec);
    if (spec.y_range) layout.yaxis.range = spec.y_range;
    Plotly.newPlot(el, traces, layout, { responsive: true, displaylogo: false });
  }

  function render(root) {
    if (typeof Plotly === "undefined") return;
    (root || document).querySelectorAll("[data-chart]").forEach(function (el) {
      try {
        var spec = JSON.parse(el.getAttribute("data-chart"));
        if (spec.kind === "lines") barChart(el, spec); else seriesChart(el, spec);
      } catch (e) { el.textContent = "Не вдалося побудувати графік: " + e; }
    });
  }

  window.PerfRadarCharts = { render: render };
  document.addEventListener("DOMContentLoaded", function () { render(document); });
  document.addEventListener("htmx:afterSwap", function (ev) { render(ev.target); });
  window.addEventListener("perfradar:theme", function () { render(document); });
})();
