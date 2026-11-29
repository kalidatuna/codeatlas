<script>
  import { onMount } from 'svelte';

  let graph = $state(null);
  let loading = $state(true);
  let error = $state('');

  let viewMode = $state('symbols'); // 'symbols' | 'files' | 'folders'
  let sidebarTab = $state('hubs'); // 'hubs' | 'cycles' | 'dead' | 'impact'
  let search = $state('');
  let langFilter = $state('all');
  let focusOnly = $state(false);
  let hideTests = $state(false);
  let moreOpen = $state(false); // secondary controls on phones
  const activePointers = new Map(); // pointerId -> {x, y}, for pinch-to-zoom
  let pinch = null;
  let firstLoad = true;
  // Folders deeper than this are merged into their ancestor so big repos stay readable.
  let folderDepthLimit = 99;
  const LARGE_GRAPH = 600;

  const TEST_PATH_RE = /(^|\/)(tests?|__tests__|spec|e2e)\//i;
  const TEST_FILE_RE = /(^|\/)test_[^/]*$|_test\.(py|go)$|\.(test|spec)\.[a-z]+$/i;
  function isTestPath(f) {
    return TEST_PATH_RE.test(f) || TEST_FILE_RE.test(f);
  }
  let selectedId = $state(null);
  let pathTargetId = $state('');
  let highlightedCycle = $state(null);

  let impactData = $state(null);
  let impactLoading = $state(false);

  let snippet = $state(null);
  let snippetLoading = $state(false);

  // Pan & zoom state
  let pan = $state({ x: 0, y: 0 });
  let zoom = $state(1);
  let draggingCanvas = $state(false);
  let draggingNode = $state(null);
  let dragStart = { x: 0, y: 0 };
  let pointerDownPos = { x: 0, y: 0 };
  let didDrag = false;
  let panWithSecondary = false; // right/middle button or Ctrl+left: pan, never clear selection

  // Resizable side panels (desktop). Widths are a per-viewer convenience kept in localStorage.
  const PANEL_DEFAULTS = { sidebar: 250, inspector: 340 };
  function loadPanelWidths() {
    try {
      const saved = JSON.parse(localStorage.getItem('codeatlas:panels') || '{}');
      return {
        sidebar: Number.isFinite(saved.sidebar) ? saved.sidebar : PANEL_DEFAULTS.sidebar,
        inspector: Number.isFinite(saved.inspector) ? saved.inspector : PANEL_DEFAULTS.inspector,
      };
    } catch {
      return { ...PANEL_DEFAULTS };
    }
  }
  let panelWidths = $state(loadPanelWidths());
  let resizing = $state(null); // 'sidebar' | 'inspector' | null

  function savePanelWidths() {
    try {
      localStorage.setItem('codeatlas:panels', JSON.stringify(panelWidths));
    } catch {
      /* private mode or blocked storage: widths simply reset next time */
    }
  }

  function startResize(e, which) {
    e.preventDefault();
    resizing = which;
    e.currentTarget.setPointerCapture?.(e.pointerId);
  }

  function onResizeMove(e) {
    if (!resizing) return;
    const max = Math.max(260, window.innerWidth * 0.45);
    const width = resizing === 'sidebar' ? e.clientX : window.innerWidth - e.clientX;
    panelWidths = { ...panelWidths, [resizing]: Math.round(Math.min(max, Math.max(170, width))) };
  }

  function endResize() {
    if (!resizing) return;
    resizing = null;
    savePanelWidths();
  }

  function resetPanel(which) {
    panelWidths = { ...panelWidths, [which]: PANEL_DEFAULTS[which] };
    savePanelWidths();
  }

  function isPanGesture(e) {
    return e.button === 1 || e.button === 2 || (e.button === 0 && (e.ctrlKey || e.metaKey));
  }

  function startPan(e) {
    draggingCanvas = true;
    draggingNode = null;
    didDrag = false;
    panWithSecondary = isPanGesture(e);
    pointerDownPos = { x: e.clientX, y: e.clientY };
    dragStart = { x: e.clientX - pan.x, y: e.clientY - pan.y };
  }
  let canvasEl = $state(null);
  let svgEl = $state(null);

  let positions = $state({});

  // Static site mode (`codeatlas export --format site`): no API server, the graph is read
  // from graph.json next to index.html and blast radius is computed in the browser.
  const STATIC_MODE = typeof document !== 'undefined' &&
    Boolean(document.querySelector('meta[name="codeatlas-static"]'));
  let siteMeta = $state({});
  // Presentation mode (`?present`): full-screen graph with a floating detail card, for demos,
  // screen recordings and vertical videos.
  const PRESENT = typeof location !== 'undefined' && new URLSearchParams(location.search).has('present');
  let embeddedSources = null;

  const LANG_COLORS = {
    python: '#3b82f6',
    javascript: '#eab308',
    typescript: '#06b6d4',
    svelte: '#f97316',
    go: '#14b8a6',
    rust: '#ef4444',
    java: '#a855f7',
    c: '#64748b',
    cpp: '#ec4899',
  };

  async function loadGraph(rescan = false) {
    loading = true;
    error = '';
    try {
      const res = STATIC_MODE
        ? await fetch('graph.json')
        : await fetch(rescan ? '/api/graph?rescan=1' : '/api/graph');
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = expandCompact(await res.json());
      siteMeta = data.site || {};
      if (firstLoad) {
        firstLoad = false;
        const files = data.files.length;
        const tests = data.files.filter((f) => isTestPath(f.path)).length;
        // Big repos open on the folder overview with tests hidden: the symbol hairball of a
        // 3,000-file project tells nobody anything on first sight.
        if (files > 150 && tests / Math.max(files, 1) > 0.15) hideTests = true;
        if (files > 400 && !PRESENT) viewMode = 'folders';
      }
      folderDepthLimit = data.files.length > 150 ? 2 : 99;
      graph = data;
      impactData = null;
      recomputeLayout();
      if (selectedId && !data.nodes.some((n) => n.id === selectedId)) {
        selectedId = null;
        snippet = null;
      }
    } catch (err) {
      error = err.message || 'Failed to load graph';
    } finally {
      loading = false;
    }
  }

  // Static sites store edges as [sourceIndex, targetIndex, count] to stay small.
  function expandCompact(data) {
    if (data.format !== 'compact') return data;
    const ids = data.nodes.map((n) => n.id);
    const paths = data.files.map((f) => f.path);
    return {
      ...data,
      edges: data.edges.map(([s, t, c]) => ({ source: ids[s], target: ids[t], call_count: c })),
      file_edges: data.file_edges.map(([s, t, c]) => ({ source: paths[s], target: paths[t], call_count: c })),
      cycles: data.cycles.map((cyc) => cyc.map((i) => ids[i])),
    };
  }

  function buildFileNodesAndEdges(data) {
    const fileIn = {};
    const fileOut = {};
    for (const e of data.file_edges || []) {
      fileOut[e.source] = (fileOut[e.source] || 0) + 1;
      fileIn[e.target] = (fileIn[e.target] || 0) + 1;
    }
    const nodes = data.files.map((f) => ({
      id: f.path,
      name: f.path.split('/').pop(),
      kind: 'file',
      file: f.path,
      language: f.language,
      start_line: 1,
      end_line: Math.min(f.lines, 120),
      docstring: `${f.lines} lines · ${f.symbol_count} symbols`,
      fan_in: fileIn[f.path] || 0,
      fan_out: fileOut[f.path] || 0,
    }));
    return { nodes, edges: data.file_edges || [] };
  }

  // Mirrors analysis.assess_risk.
  function assessRisk(changed, impacted, files, entrypoints, tests, maxFanIn) {
    let score = 0;
    const reasons = [];
    if (impacted >= 4) { score += impacted >= 50 ? 3 : impacted >= 15 ? 2 : 1; reasons.push(`${impacted} upstream callers are affected`); }
    if (files >= 6) { score += files >= 15 ? 2 : 1; reasons.push(`the change reaches ${files} files`); }
    if (entrypoints >= 1) { score += entrypoints >= 5 ? 2 : 1; reasons.push(`${entrypoints} entrypoint(s) depend on it`); }
    if (maxFanIn >= 8) { score += maxFanIn >= 20 ? 2 : 1; reasons.push(`a changed symbol is called from ${maxFanIn} places`); }
    if (changed && tests === 0) { score += 2; reasons.push('no test reaches the changed code'); }
    if (!changed) return { level: 'NONE', score: 0, reasons: ['no analysed symbols changed'] };
    const level = score <= 1 ? 'LOW' : score <= 3 ? 'MEDIUM' : score <= 6 ? 'HIGH' : 'CRITICAL';
    return { level, score, reasons };
  }

  // Mirrors analysis.compute_impact for explicit file/symbol seeds (static site mode).
  function computeImpactLocal(opts, maxDepth = 8) {
    const nodeMap = new Map(graph.nodes.map((n) => [n.id, n]));
    const callers = new Map();
    for (const e of graph.edges) {
      if (e.source === e.target) continue;
      if (!callers.has(e.target)) callers.set(e.target, []);
      callers.get(e.target).push(e.source);
    }
    const seeds = graph.nodes.filter((n) => (opts.file ? n.file === opts.file : n.id === opts.symbol));
    const hop = new Map(seeds.map((n) => [n.id, 0]));
    const via = new Map();
    const queue = seeds.map((n) => n.id);
    for (let head = 0; head < queue.length; head++) {
      const cur = queue[head];
      if (hop.get(cur) >= maxDepth) continue;
      for (const c of callers.get(cur) || []) {
        if (!hop.has(c)) {
          hop.set(c, hop.get(cur) + 1);
          via.set(c, cur);
          queue.push(c);
        }
      }
    }
    const isTest = (f) => /(^|\/)(tests?|__tests__|spec|e2e)\//i.test(f) || /(^|\/)test_|_test\.(py|go)$|\.(test|spec)\./i.test(f);
    const impacted = [];
    const entrypoints = [];
    const tests = [];
    const files = new Set(seeds.map((n) => n.file));
    for (const [id, h] of hop) {
      const n = nodeMap.get(id);
      if (!n) continue;
      files.add(n.file);
      const entry = { id: n.id, name: n.name, file: n.file, kind: n.kind, start_line: n.start_line, hop: h, fan_in: n.fan_in, via: via.get(id) || null };
      if (h > 0) impacted.push(entry);
      if (n.kind !== 'class' && (isTest(n.file) || n.name.startsWith('test_'))) tests.push(entry);
      else if (n.kind !== 'class' && n.fan_in === 0) entrypoints.push(entry);
    }
    impacted.sort((a, b) => a.hop - b.hop || b.fan_in - a.fan_in);
    entrypoints.sort((a, b) => a.hop - b.hop);
    const risk = assessRisk(seeds.length, impacted.length, files.size, entrypoints.length, tests.length,
      Math.max(0, ...seeds.map((n) => n.fan_in)));
    return {
      risk,
      source: 'explicit',
      changed_files: [...new Set(seeds.map((n) => n.file))],
      changed_symbols: seeds.map((n) => ({ id: n.id, name: n.name, file: n.file })),
      impacted_symbols: impacted,
      impacted_files: [...files].sort(),
      affected_entrypoints: entrypoints,
      affected_tests: tests,
      summary: {
        changed_file_count: new Set(seeds.map((n) => n.file)).size,
        changed_symbol_count: seeds.length,
        impacted_symbol_count: impacted.length,
        impacted_file_count: files.size,
        entrypoint_count: entrypoints.length,
        test_count: tests.length,
        max_depth: maxDepth,
      },
    };
  }

  function focusImpact() {
    requestAnimationFrame(() => {
      const hit = visibleNodes.filter((n) => impactSeedSet.has(n.id) || impactUpstreamSet.has(n.id));
      if (hit.length) fitToView(hit);
    });
  }

  async function loadImpact(opts = {}) {
    if (!graph) return;
    if (STATIC_MODE) {
      if (!opts.file && !opts.symbol) return;
      impactData = computeImpactLocal(opts);
      sidebarTab = 'impact';
      if (viewMode === 'folders') {
        viewMode = 'symbols';
        recomputeLayout();
      }
      focusImpact();
      return;
    }
    impactLoading = true;
    try {
      const params = new URLSearchParams();
      if (opts.file) {
        params.set('file', opts.file);
        params.set('git', '0');
      } else if (opts.symbol) {
        params.set('symbol', opts.symbol);
        params.set('git', '0');
      } else {
        params.set('git', '1');
      }
      const res = await fetch(`/api/impact?${params.toString()}`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      impactData = await res.json();
      sidebarTab = 'impact';
      focusImpact();
      if (viewMode === 'folders') {
        viewMode = 'symbols';
        recomputeLayout();
      }
    } catch {
      impactData = null;
    } finally {
      impactLoading = false;
    }
  }

  function folderOf(filePath, depth = folderDepthLimit) {
    const parts = filePath.split('/');
    parts.pop();
    return parts.length ? parts.slice(0, depth).join('/') : '(root)';
  }

  function buildFolderNodesAndEdges(data) {
    const groups = new Map();
    for (const f of data.files) {
      const dir = folderOf(f.path);
      let g = groups.get(dir);
      if (!g) {
        g = {
          id: dir,
          name: dir,
          kind: 'folder',
          file: f.path,
          fileCount: 0,
          symbolCount: 0,
          langCounts: {},
        };
        groups.set(dir, g);
      }
      g.fileCount += 1;
      g.symbolCount += f.symbol_count || 0;
      g.langCounts[f.language] = (g.langCounts[f.language] || 0) + 1;
    }

    const edgeMap = new Map();
    const folderIn = {};
    const folderOut = {};
    for (const e of data.file_edges || []) {
      const sf = folderOf(e.source);
      const tf = folderOf(e.target);
      if (sf === tf) continue;
      const key = `${sf}->${tf}`;
      edgeMap.set(key, (edgeMap.get(key) || 0) + (e.call_count || 1));
    }

    const edges = [];
    for (const [key, cnt] of edgeMap.entries()) {
      const [source, target] = key.split('->');
      edges.push({ source, target, call_count: cnt });
      folderOut[source] = (folderOut[source] || 0) + 1;
      folderIn[target] = (folderIn[target] || 0) + 1;
    }

    const nodes = [...groups.values()].map((g) => {
      const domLang = Object.entries(g.langCounts).sort((a, b) => b[1] - a[1])[0]?.[0] || 'python';
      return {
        id: g.id,
        name: g.name,
        kind: 'folder',
        file: g.file,
        language: domLang,
        start_line: 1,
        end_line: 1,
        docstring: `${g.fileCount} files · ${g.symbolCount} symbols`,
        fan_in: folderIn[g.id] || 0,
        fan_out: folderOut[g.id] || 0,
      };
    });

    return { nodes, edges };
  }

  function recomputeLayout() {
    if (!graph) return;
    layoutNodes(rankedNodes, activeData.edges);
  }

  // On phones the details sheet covers the lower part of the canvas; fit into what is visible.
  function coveredBottom() {
    if (!canvasEl || typeof window === 'undefined' || window.innerWidth > 900 || !selectedId) return 0;
    const rect = canvasEl.getBoundingClientRect();
    return Math.max(0, rect.bottom - window.innerHeight * 0.45);
  }

  function fitToView(nodes, posMap = null) {
    if (!canvasEl || !nodes || nodes.length === 0) return;
    const width = canvasEl.clientWidth || 900;
    const height = Math.max(160, (canvasEl.clientHeight || 600) - coveredBottom());
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    for (const n of nodes) {
      const p = posMap ? posMap[n.id] : posOf(n.id);
      if (!p) continue;
      if (p.x < minX) minX = p.x;
      if (p.x > maxX) maxX = p.x;
      if (p.y < minY) minY = p.y;
      if (p.y > maxY) maxY = p.y;
    }
    if (!Number.isFinite(minX)) return;
    const pad = 90;
    const spanX = Math.max(maxX - minX + pad * 2, 240);
    const spanY = Math.max(maxY - minY + pad * 2, 240);
    const nextZoom = Math.max(0.25, Math.min(1.25, Math.min(width / spanX, height / spanY)));
    const cx = (minX + maxX) / 2;
    const cy = (minY + maxY) / 2;
    zoom = nextZoom;
    pan = {
      x: width / 2 - cx * nextZoom,
      y: height / 2 - cy * nextZoom,
    };
  }

  // Only the most connected nodes are drawn by default (see visibleNodes), so they get a
  // compact central grid; the long tail is parked on rings around it and only appears when
  // searched for or highlighted. Laying all nodes on one big grid pushed the top hubs far
  // off-screen on large repos.
  const LAYOUT_CORE = 250;

  function layoutNodes(nodes, edges) {
    const pos = {};
    const spacing = 165;
    const core = nodes.slice(0, LAYOUT_CORE);
    const cols = Math.ceil(Math.sqrt(Math.max(core.length, 1)));

    core.forEach((n, idx) => {
      const col = idx % cols;
      const row = Math.floor(idx / cols);
      pos[n.id] = {
        x: (col - cols / 2) * spacing + 480,
        y: (row - cols / 2) * spacing + 320,
      };
    });

    const tail = nodes.slice(LAYOUT_CORE);
    let ringRadius = (cols / 2 + 2) * spacing;
    let placed = 0;
    while (placed < tail.length) {
      const perRing = Math.max(12, Math.floor((2 * Math.PI * ringRadius) / spacing));
      for (let k = 0; k < perRing && placed < tail.length; k++, placed++) {
        const angle = (2 * Math.PI * k) / perRing;
        pos[tail[placed].id] = {
          x: 480 + Math.cos(angle) * ringRadius,
          y: 320 + Math.sin(angle) * ringRadius,
        };
      }
      ringRadius += spacing;
    }

    const simNodes = core.slice(0, 220);
    const simIds = new Set(simNodes.map((n) => n.id));
    const simEdges = edges.filter((e) => simIds.has(e.source) && simIds.has(e.target));
    const maxIters = simNodes.length > 140 ? 28 : 42;
    const cellSize = 340;
    const useGrid = simNodes.length > 75;

    for (let iter = 0; iter < maxIters; iter++) {
      const disp = {};
      for (const n of simNodes) disp[n.id] = { x: 0, y: 0 };

      if (useGrid) {
        const grid = new Map();
        for (const n of simNodes) {
          const p = pos[n.id];
          const cx = Math.floor(p.x / cellSize);
          const cy = Math.floor(p.y / cellSize);
          const key = `${cx},${cy}`;
          let bucket = grid.get(key);
          if (!bucket) {
            bucket = [];
            grid.set(key, bucket);
          }
          bucket.push(n.id);
        }
        for (const n of simNodes) {
          const a = n.id;
          const pa = pos[a];
          const cx = Math.floor(pa.x / cellSize);
          const cy = Math.floor(pa.y / cellSize);
          for (let ox = -1; ox <= 1; ox++) {
            for (let oy = -1; oy <= 1; oy++) {
              const bucket = grid.get(`${cx + ox},${cy + oy}`);
              if (!bucket) continue;
              for (const b of bucket) {
                if (a >= b) continue;
                const dx = pa.x - pos[b].x;
                const dy = pa.y - pos[b].y;
                const dist2 = dx * dx + dy * dy + 0.01;
                if (dist2 < 110000) {
                  const dist = Math.sqrt(dist2);
                  const force = 4400 / dist2;
                  const fx = (dx / dist) * force * 18;
                  const fy = (dy / dist) * force * 18;
                  disp[a].x += fx;
                  disp[a].y += fy;
                  disp[b].x -= fx;
                  disp[b].y -= fy;
                }
              }
            }
          }
        }
      } else {
        for (let i = 0; i < simNodes.length; i++) {
          for (let j = i + 1; j < simNodes.length; j++) {
            const a = simNodes[i].id;
            const b = simNodes[j].id;
            const dx = pos[a].x - pos[b].x;
            const dy = pos[a].y - pos[b].y;
            const dist2 = dx * dx + dy * dy + 0.01;
            if (dist2 < 110000) {
              const dist = Math.sqrt(dist2);
              const force = 4400 / dist2;
              const fx = (dx / dist) * force * 18;
              const fy = (dy / dist) * force * 18;
              disp[a].x += fx;
              disp[a].y += fy;
              disp[b].x -= fx;
              disp[b].y -= fy;
            }
          }
        }
      }

      for (const e of simEdges) {
        const dx = pos[e.target].x - pos[e.source].x;
        const dy = pos[e.target].y - pos[e.source].y;
        const dist = Math.sqrt(dx * dx + dy * dy) + 0.01;
        const force = (dist - 155) * 0.06;
        const fx = (dx / dist) * force;
        const fy = (dy / dist) * force;
        disp[e.source].x += fx;
        disp[e.source].y += fy;
        disp[e.target].x -= fx;
        disp[e.target].y -= fy;
      }

      let maxStep = 0;
      for (const n of simNodes) {
        const sx = Math.max(-24, Math.min(24, disp[n.id].x));
        const sy = Math.max(-24, Math.min(24, disp[n.id].y));
        pos[n.id].x += sx;
        pos[n.id].y += sy;
        const step = Math.abs(sx) + Math.abs(sy);
        if (step > maxStep) maxStep = step;
      }
      if (maxStep < 0.8) break;
    }

    positions = pos;
    requestAnimationFrame(() => fitToView(core, pos));
  }

  async function selectNode(node) {
    selectedId = node.id;
    if (viewMode === 'symbols' && activeData.nodes.length > LARGE_GRAPH) focusOnly = true;
    pathTargetId = '';
    highlightedCycle = null;
    snippet = null;
    if (node.kind === 'folder') {
      snippetLoading = false;
      return;
    }
    snippetLoading = true;
    if (STATIC_MODE) {
      try {
        if (siteMeta.embedded_source) {
          embeddedSources ??= await (await fetch('sources.json')).json();
          const lines = (embeddedSources[node.file] || '').split('\n');
          if (selectedId === node.id && embeddedSources[node.file] !== undefined) {
            snippet = { content: lines.slice(node.start_line - 1, node.end_line).join('\n') };
          }
        }
      } catch {
        snippet = null;
      } finally {
        if (selectedId === node.id) snippetLoading = false;
      }
      return;
    }
    try {
      const params = new URLSearchParams({
        path: node.file,
        start: String(node.start_line),
        end: String(node.end_line),
      });
      const res = await fetch(`/api/file?${params.toString()}`);
      if (res.ok && selectedId === node.id) {
        snippet = await res.json();
      }
    } catch {
      if (selectedId === node.id) snippet = null;
    } finally {
      if (selectedId === node.id) snippetLoading = false;
    }
  }

  function switchView(mode) {
    viewMode = mode;
    selectedId = null;
    pathTargetId = '';
    focusOnly = false;
    highlightedCycle = null;
    impactData = null;
    snippet = null;
    recomputeLayout();
  }

  function toggleHideTests() {
    hideTests = !hideTests;
    selectedId = null;
    focusOnly = false;
    impactData = null;
    recomputeLayout();
  }

  // The graph as the user wants to see it (optionally without test code), with fan-in/out
  // recomputed so hubs reflect production code only.
  let baseGraph = $derived.by(() => {
    if (!graph || !hideTests) return graph;
    const keepNodes = graph.nodes.filter((n) => !isTestPath(n.file));
    const keep = new Set(keepNodes.map((n) => n.id));
    const edges = graph.edges.filter((e) => keep.has(e.source) && keep.has(e.target));
    const fin = new Map();
    const fout = new Map();
    for (const e of edges) {
      fout.set(e.source, (fout.get(e.source) || 0) + 1);
      fin.set(e.target, (fin.get(e.target) || 0) + 1);
    }
    return {
      ...graph,
      nodes: keepNodes.map((n) => ({ ...n, fan_in: fin.get(n.id) || 0, fan_out: fout.get(n.id) || 0 })),
      edges,
      files: graph.files.filter((f) => !isTestPath(f.path)),
      file_edges: (graph.file_edges || []).filter((e) => !isTestPath(e.source) && !isTestPath(e.target)),
    };
  });

  let activeData = $derived.by(() => {
    if (!baseGraph) return { nodes: [], edges: [] };
    if (viewMode === 'files') return buildFileNodesAndEdges(baseGraph);
    if (viewMode === 'folders') return buildFolderNodesAndEdges(baseGraph);
    return { nodes: baseGraph.nodes, edges: baseGraph.edges };
  });

  // Sorted once per view: every list, cap and layout below walks this order instead of
  // re-sorting tens of thousands of nodes on each click.
  let rankedNodes = $derived(
    [...activeData.nodes].sort((a, b) => (b.fan_in + b.fan_out) - (a.fan_in + a.fan_out))
  );
  let rankIndex = $derived(new Map(rankedNodes.map((n, i) => [n.id, i])));

  let adjMaps = $derived.by(() => {
    const nodeMap = new Map();
    const outMap = new Map();
    const inMap = new Map();
    for (const n of activeData.nodes) {
      nodeMap.set(n.id, n);
    }
    for (const e of activeData.edges) {
      if (!outMap.has(e.source)) outMap.set(e.source, []);
      outMap.get(e.source).push(e.target);
      if (!inMap.has(e.target)) inMap.set(e.target, []);
      inMap.get(e.target).push(e.source);
    }
    return { nodeMap, outMap, inMap };
  });

  let impactSeedSet = $derived.by(() => {
    if (!impactData) return new Set();
    if (viewMode === 'files') return new Set(impactData.changed_files || []);
    if (viewMode === 'symbols') return new Set((impactData.changed_symbols || []).map((s) => s.id));
    return new Set();
  });

  let impactUpstreamSet = $derived.by(() => {
    if (!impactData) return new Set();
    if (viewMode === 'files') {
      const seeds = impactSeedSet;
      return new Set((impactData.impacted_files || []).filter((f) => !seeds.has(f)));
    }
    if (viewMode === 'symbols') return new Set((impactData.impacted_symbols || []).map((s) => s.id));
    return new Set();
  });

  // Only the closest/most important part of a big blast radius is drawn; the full list stays
  // in the sidebar. Thousands of red lines into one dot help nobody.
  const IMPACT_DRAW_LIMIT = 80;
  let impactShown = $derived.by(() => {
    if (!impactData) return new Set();
    if (viewMode === 'files') return new Set((impactData.impacted_files || []).slice(0, IMPACT_DRAW_LIMIT));
    if (viewMode === 'symbols') {
      return new Set((impactData.impacted_symbols || []).slice(0, IMPACT_DRAW_LIMIT).map((s) => s.id));
    }
    return new Set();
  });

  let impactByFolder = $derived.by(() => {
    if (!impactData) return [];
    const counts = new Map();
    for (const sym of impactData.impacted_symbols || []) {
      const dir = folderOf(sym.file, 2);
      counts.set(dir, (counts.get(dir) || 0) + 1);
    }
    return [...counts.entries()].sort((a, b) => b[1] - a[1]).slice(0, 6);
  });

  // Focus mode: callers in columns on the left, callees on the right, two hops deep.
  // Readable at any repository size, unlike the full graph.
  const EGO_PER_COLUMN = 18;
  let egoLayout = $derived.by(() => {
    if (!focusOnly || !selectedId || !adjMaps.nodeMap.has(selectedId)) return null;
    const columns = new Map([[0, [selectedId]]]);
    const placed = new Set([selectedId]);
    const hidden = { callers: 0, callees: 0 };
    for (const [dir, map, key] of [[-1, adjMaps.inMap, 'callers'], [1, adjMaps.outMap, 'callees']]) {
      let frontier = [selectedId];
      for (let hop = 1; hop <= 2; hop++) {
        const next = [];
        for (const id of frontier) {
          for (const nb of map.get(id) || []) {
            if (!placed.has(nb)) {
              placed.add(nb);
              next.push(nb);
            }
          }
        }
        next.sort((a, b) => (rankIndex.get(a) ?? 1e9) - (rankIndex.get(b) ?? 1e9));
        const cap = hop === 1 ? EGO_PER_COLUMN : Math.floor(EGO_PER_COLUMN / 2);
        hidden[key] += Math.max(0, next.length - cap);
        const shown = next.slice(0, cap);
        if (shown.length) columns.set(dir * hop, shown);
        frontier = shown;
      }
    }
    const pos = {};
    const nodes = [];
    for (const [col, ids] of columns) {
      ids.forEach((id, i) => {
        pos[id] = { x: col * 320, y: (i - (ids.length - 1) / 2) * 62 };
        const n = adjMaps.nodeMap.get(id);
        if (n) nodes.push(n);
      });
    }
    return { nodes, pos, hidden };
  });

  $effect(() => {
    if (egoLayout) {
      const layout = egoLayout;
      requestAnimationFrame(() => fitToView(layout.nodes, layout.pos));
    }
  });

  function posOf(id) {
    return (egoLayout && egoLayout.pos[id]) || positions[id];
  }

  let visibleNodes = $derived.by(() => {
    if (egoLayout) return egoLayout.nodes;
    const q = search.trim().toLowerCase();
    const out = [];
    const ids = new Set();
    for (const n of rankedNodes) {
      if (out.length >= 250) break;
      if (langFilter !== 'all' && n.language !== langFilter) continue;
      if (q && !n.name.toLowerCase().includes(q) && !n.file.toLowerCase().includes(q)) continue;
      out.push(n);
      ids.add(n.id);
    }
    // Always keep the selection, a highlighted cycle and the drawn part of the blast radius.
    for (const id of [selectedId, ...cycleNodeSet, ...impactSeedSet, ...impactShown]) {
      if (id && !ids.has(id)) {
        const n = adjMaps.nodeMap.get(id);
        if (n) {
          out.push(n);
          ids.add(id);
        }
      }
    }
    return out;
  });

  let neighborSet = $derived.by(() => {
    const s = new Set();
    if (!selectedId) return s;
    for (const id of adjMaps.inMap.get(selectedId) || []) s.add(id);
    for (const id of adjMaps.outMap.get(selectedId) || []) s.add(id);
    return s;
  });

  let visibleIds = $derived(new Set(visibleNodes.map((n) => n.id)));

  let visibleEdges = $derived.by(() =>
    activeData.edges.filter((e) => visibleIds.has(e.source) && visibleIds.has(e.target))
  );

  let selectedNode = $derived(
    adjMaps.nodeMap.get(selectedId) ?? null
  );

  let selectedCallers = $derived.by(() => {
    if (!selectedId) return [];
    const ids = new Set(adjMaps.inMap.get(selectedId) || []);
    return [...ids].map((id) => adjMaps.nodeMap.get(id)).filter(Boolean);
  });

  let selectedCallees = $derived.by(() => {
    if (!selectedId) return [];
    const ids = new Set(adjMaps.outMap.get(selectedId) || []);
    return [...ids].map((id) => adjMaps.nodeMap.get(id)).filter(Boolean);
  });

  // Uses the unfiltered graph: a helper only called from tests is not dead.
  let deadSymbols = $derived.by(() => {
    if (!graph) return [];
    return graph.nodes.filter(
      (n) =>
        n.kind !== 'class' &&
        n.fan_in === 0 &&
        !n.ref_count &&
        (!hideTests || !isTestPath(n.file)) &&
        (langFilter === 'all' || n.language === langFilter)
    );
  });

  let filteredHubs = $derived.by(() => {
    const out = [];
    for (const n of rankedNodes) {
      if (out.length >= 10) break;
      if (langFilter !== 'all' && n.language !== langFilter) continue;
      if (n.fan_in + n.fan_out > 0) out.push(n);
    }
    return out;
  });

  // Shortest directed call path from selectedId -> pathTargetId via BFS
  let shortestPath = $derived.by(() => {
    if (!selectedId || !pathTargetId || selectedId === pathTargetId) return null;
    const queue = [[selectedId]];
    let head = 0;
    const visited = new Set([selectedId]);
    while (head < queue.length) {
      const path = queue[head++];
      const tail = path[path.length - 1];
      if (tail === pathTargetId) return path;
      for (const next of adjMaps.outMap.get(tail) || []) {
        if (!visited.has(next)) {
          visited.add(next);
          queue.push([...path, next]);
        }
      }
    }
    return [];
  });

  let pathEdgeSet = $derived.by(() => {
    const s = new Set();
    if (shortestPath && shortestPath.length > 1) {
      for (let i = 0; i < shortestPath.length - 1; i++) {
        s.add(`${shortestPath[i]}->${shortestPath[i + 1]}`);
      }
    }
    return s;
  });

  let pathOptions = $derived.by(() => {
    if (!selectedId) return [];
    const reachable = new Set();
    const q = [selectedId];
    let head = 0;
    while (head < q.length && reachable.size < 200) {
      const cur = q[head++];
      for (const nxt of adjMaps.outMap.get(cur) || []) {
        if (nxt !== selectedId && !reachable.has(nxt)) {
          reachable.add(nxt);
          q.push(nxt);
        }
      }
    }
    const items = [...reachable].map((id) => adjMaps.nodeMap.get(id)).filter(Boolean);
    for (const n of rankedNodes) {
      if (items.length >= 250) break;
      if (n.id !== selectedId && !reachable.has(n.id)) items.push(n);
    }
    return items;
  });

  let cycleNodeSet = $derived(new Set(highlightedCycle || []));

  // Searching can surface nodes parked outside the core grid: bring the matches into view.
  $effect(() => {
    const q = search.trim().toLowerCase();
    if (!q) return;
    const timer = setTimeout(() => {
      const hits = visibleNodes.filter(
        (n) => n.name.toLowerCase().includes(q) || n.file.toLowerCase().includes(q)
      );
      fitToView(hits.length ? hits : visibleNodes);
    }, 250);
    return () => clearTimeout(timer);
  });

  function resetView() {
    search = '';
    langFilter = 'all';
    focusOnly = false;
    highlightedCycle = null;
    impactData = null;
    if (sidebarTab === 'impact') sidebarTab = 'hubs';
    fitToView(visibleNodes);
  }

  function onWheel(e) {
    e.preventDefault();
    if (!canvasEl) return;
    const rect = canvasEl.getBoundingClientRect();
    const mx = e.clientX - rect.left;
    const my = e.clientY - rect.top;
    const factor = e.deltaY < 0 ? 1.1 : 0.9;
    const nextZoom = Math.max(0.2, Math.min(3.5, zoom * factor));
    const scale = nextZoom / zoom;
    pan = {
      x: mx - (mx - pan.x) * scale,
      y: my - (my - pan.y) * scale,
    };
    zoom = nextZoom;
  }

  function zoomAt(factor, cx, cy) {
    const nextZoom = Math.max(0.15, Math.min(4, zoom * factor));
    const scale = nextZoom / zoom;
    pan = { x: cx - (cx - pan.x) * scale, y: cy - (cy - pan.y) * scale };
    zoom = nextZoom;
  }

  function zoomButton(factor) {
    if (!canvasEl) return;
    zoomAt(factor, canvasEl.clientWidth / 2, canvasEl.clientHeight / 2);
  }

  function pinchState() {
    const pts = [...activePointers.values()];
    const rect = canvasEl.getBoundingClientRect();
    return {
      dist: Math.hypot(pts[0].x - pts[1].x, pts[0].y - pts[1].y) || 1,
      cx: (pts[0].x + pts[1].x) / 2 - rect.left,
      cy: (pts[0].y + pts[1].y) / 2 - rect.top,
    };
  }

  function onCanvasPointerDown(e) {
    activePointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (activePointers.size === 2 && canvasEl) {
      // Two fingers: pinch-zoom and pan together; cancel any single-finger drag.
      pinch = pinchState();
      draggingCanvas = false;
      draggingNode = null;
      didDrag = true;
      return;
    }
    if (isPanGesture(e)) {
      e.preventDefault();
      startPan(e);
      return;
    }
    if (e.target.closest('[data-node-id]')) return;
    startPan(e);
  }

  function onNodePointerDown(e, nodeId) {
    if (isPanGesture(e)) return; // let the canvas pan even when the press starts on a node
    e.stopPropagation();
    activePointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (activePointers.size === 2 && canvasEl) {
      pinch = pinchState();
      draggingNode = null;
      didDrag = true;
      return;
    }
    draggingNode = nodeId;
    didDrag = false;
    pointerDownPos = { x: e.clientX, y: e.clientY };
    dragStart = { x: e.clientX, y: e.clientY };
  }

  function onPointerMove(e) {
    if (activePointers.has(e.pointerId)) activePointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (pinch && activePointers.size >= 2) {
      const now = pinchState();
      zoomAt(now.dist / pinch.dist, now.cx, now.cy);
      pan = { x: pan.x + (now.cx - pinch.cx), y: pan.y + (now.cy - pinch.cy) };
      pinch = now;
      return;
    }
    if (draggingCanvas || draggingNode) {
      const dist = Math.hypot(e.clientX - pointerDownPos.x, e.clientY - pointerDownPos.y);
      if (dist > 4) didDrag = true;
    }
    if (draggingCanvas) {
      pan = { x: e.clientX - dragStart.x, y: e.clientY - dragStart.y };
    } else if (draggingNode) {
      const dx = (e.clientX - dragStart.x) / zoom;
      const dy = (e.clientY - dragStart.y) / zoom;
      dragStart = { x: e.clientX, y: e.clientY };
      const cur = positions[draggingNode];
      if (cur) {
        positions = {
          ...positions,
          [draggingNode]: { x: cur.x + dx, y: cur.y + dy },
        };
      }
    }
  }

  function centerOnNode(nodeId) {
    if (!canvasEl || !positions[nodeId]) return;
    const rect = canvasEl.getBoundingClientRect();
    const p = positions[nodeId];
    pan = {
      x: rect.width / 2 - p.x * zoom,
      y: rect.height / 2 - p.y * zoom,
    };
  }

  function onPointerUp(e) {
    if (e) activePointers.delete(e.pointerId);
    if (pinch) {
      if (activePointers.size < 2) pinch = null;
      draggingCanvas = false;
      draggingNode = null;
      return;
    }
    if (draggingCanvas && !didDrag && !panWithSecondary) {
      selectedId = null;
      pathTargetId = '';
      highlightedCycle = null;
      snippet = null;
    }
    draggingCanvas = false;
    draggingNode = null;
    panWithSecondary = false;
  }

  function exportSvg() {
    if (!svgEl) return;
    const clone = svgEl.cloneNode(true);
    const width = svgEl.clientWidth || 1200;
    const height = svgEl.clientHeight || 800;
    clone.setAttribute('xmlns', 'http://www.w3.org/2000/svg');
    clone.setAttribute('width', String(width));
    clone.setAttribute('height', String(height));
    clone.setAttribute('viewBox', `0 0 ${width} ${height}`);
    const bg = document.createElementNS('http://www.w3.org/2000/svg', 'rect');
    bg.setAttribute('width', '100%');
    bg.setAttribute('height', '100%');
    bg.setAttribute('fill', '#020617');
    clone.insertBefore(bg, clone.firstChild);
    for (const label of clone.querySelectorAll('.node-label')) {
      label.setAttribute('fill', '#cbd5e1');
      label.setAttribute('font-size', '11px');
      label.setAttribute('font-family', 'Inter, ui-sans-serif, system-ui, sans-serif');
    }
    const serializer = new XMLSerializer();
    const raw = serializer.serializeToString(clone);
    const blob = new Blob([raw], { type: 'image/svg+xml;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `codeatlas-${viewMode}.svg`;
    a.click();
    URL.revokeObjectURL(url);
  }

  function exportMermaid() {
    const safe = (id) => 'n_' + id.replace(/[^a-zA-Z0-9]/g, '_');
    const lines = ['flowchart LR'];
    const nodeMap = new Map(visibleNodes.map((n) => [n.id, n]));
    const emitted = new Set();
    for (const e of visibleEdges.slice(0, 100)) {
      const s = nodeMap.get(e.source);
      const t = nodeMap.get(e.target);
      if (!s || !t) continue;
      for (const n of [s, t]) {
        if (!emitted.has(n.id)) {
          emitted.add(n.id);
          const cleanName = n.name.replace(/"/g, "'");
          lines.push(`  ${safe(n.id)}["${cleanName}"]`);
        }
      }
      lines.push(`  ${safe(s.id)} --> ${safe(t.id)}`);
    }
    const blob = new Blob([lines.join('\n')], { type: 'text/plain;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `codeatlas-${viewMode}.mmd`;
    a.click();
    URL.revokeObjectURL(url);
  }

  onMount(() => {
    loadGraph(false);
  });
</script>

<svelte:window onpointermove={onPointerMove} onpointerup={onPointerUp} onpointercancel={onPointerUp} />

<div class="shell" class:present={PRESENT}>
  <header class="topbar">
    <div class="brand">
      <span class="logo">◈</span>
      <div>
        <strong>CodeAtlas</strong>
        {#if graph}
          <span class="root-path" title={siteMeta.title || graph.root}>{siteMeta.title || graph.root}</span>
        {/if}
      </div>
    </div>

    {#if graph}
      <div class="stats">
        <span>{graph.stats.total_files} files</span>
        <span>{graph.stats.total_symbols} symbols</span>
        <span>{graph.stats.total_edges} edges</span>
        {#if graph.stats.cycle_count > 0}
          <span class="warn">{graph.stats.cycle_count} cycles</span>
        {/if}
        {#if graph.stats.health_score !== undefined}
          <span class="health">Health {graph.stats.health_score}/100</span>
        {/if}
      </div>
    {/if}

    <div class="controls">
      <div class="seg">
        <button class:seg-active={viewMode === 'symbols'} onclick={() => switchView('symbols')}>
          Symbols
        </button>
        <button class:seg-active={viewMode === 'files'} onclick={() => switchView('files')}>
          Files
        </button>
        <button class:seg-active={viewMode === 'folders'} onclick={() => switchView('folders')}>
          Folders
        </button>
      </div>
      <input
        type="search"
        placeholder="Search symbol or file..."
        bind:value={search}
      />
      <button class="more-btn" aria-expanded={moreOpen} onclick={() => (moreOpen = !moreOpen)}>
        {moreOpen ? 'Less' : 'More'}
      </button>
      <div class="more" class:open={moreOpen}>
      <select bind:value={langFilter}>
        <option value="all">All Languages</option>
        <option value="python">Python</option>
        <option value="javascript">JavaScript</option>
        <option value="typescript">TypeScript</option>
        <option value="svelte">Svelte</option>
        <option value="go">Go</option>
        <option value="rust">Rust</option>
        <option value="java">Java</option>
        <option value="c">C</option>
        <option value="cpp">C++</option>
      </select>
      <label class="toggle" title="Show only the selected symbol, its callers (left) and callees (right)">
        <input
          type="checkbox"
          bind:checked={focusOnly}
          disabled={!selectedId || viewMode === 'folders'}
          onchange={() => { if (!focusOnly) requestAnimationFrame(() => fitToView(rankedNodes.slice(0, 250))); }}
        />
        Focus
      </label>
      <label class="toggle" title="Hide test files from the graph, hubs and dead-code list">
        <input type="checkbox" checked={hideTests} onchange={toggleHideTests} />
        Hide tests
      </label>
      {#if !STATIC_MODE}
        <button
          class:impact-btn={Boolean(impactData)}
          onclick={() => loadImpact({ git: true })}
          disabled={impactLoading}
          title="Show git diff blast radius"
        >
          {impactLoading ? 'Tracing...' : 'Impact'}
        </button>
      {/if}
      <button onclick={resetView} title="Reset pan, zoom, and filters">
        Reset
      </button>
      <button onclick={exportMermaid} disabled={!visibleEdges.length} title="Download Mermaid diagram">
        .mmd
      </button>
      <button onclick={exportSvg} disabled={!visibleNodes.length} title="Download SVG">
        .svg
      </button>
      {#if STATIC_MODE}
        <a class="made-with" href="https://github.com/kutyfuty/codeatlas" target="_blank" rel="noopener">
          Made with CodeAtlas ↗
        </a>
      {:else}
        <button onclick={() => loadGraph(true)} disabled={loading}>
          {loading ? 'Scanning...' : 'Rescan'}
        </button>
      {/if}
      </div>
    </div>
  </header>

  <main
    class="workspace"
    class:resizing={Boolean(resizing)}
    style:--sidebar-w={`${panelWidths.sidebar}px`}
    style:--inspector-w={`${panelWidths.inspector}px`}
  >
    <aside class="sidebar">
      {#if graph}
        <div class="tabs">
          <button class:tab-active={sidebarTab === 'hubs'} onclick={() => (sidebarTab = 'hubs')}>
            Hubs
          </button>
          <button class:tab-active={sidebarTab === 'cycles'} onclick={() => (sidebarTab = 'cycles')}>
            Cycles ({graph.cycles.length})
          </button>
          <button class:tab-active={sidebarTab === 'dead'} onclick={() => (sidebarTab = 'dead')}>
            Dead ({deadSymbols.length})
          </button>
          <button class:tab-active={sidebarTab === 'impact'} onclick={() => (sidebarTab = 'impact')}>
            Impact
          </button>
        </div>

        {#if sidebarTab === 'hubs'}
          <section>
            <h3>{viewMode === 'folders' ? 'Folder Clusters' : viewMode === 'files' ? 'Top File Hubs' : 'Top Hubs'}</h3>
            <ul class="list">
              {#each filteredHubs as hub}
                <li>
                  <button
                    class="list-btn"
                    class:active={selectedId === hub.id}
                    onclick={() => {
                      const found = activeData.nodes.find((n) => n.id === hub.id) || graph.nodes.find((n) => n.id === hub.id);
                      if (found) selectNode(found);
                    }}
                  >
                    <span class="sym-name">{hub.name}</span>
                    <span class="meta">in:{hub.fan_in} out:{hub.fan_out}</span>
                  </button>
                </li>
              {:else}
                <li class="muted">No call hubs detected.</li>
              {/each}
            </ul>
          </section>
        {:else if sidebarTab === 'cycles'}
          <section>
            <h3>Circular Dependencies</h3>
            <ul class="list">
              {#each graph.cycles as cyc, idx}
                <li>
                  <button
                    class="list-btn"
                    class:active={highlightedCycle === cyc}
                    onclick={() => {
                      if (viewMode !== 'symbols') switchView('symbols');
                      search = '';
                      langFilter = 'all';
                      focusOnly = false;
                      highlightedCycle = cyc;
                      selectedId = null;
                      pathTargetId = '';
                    }}
                  >
                    <span class="sym-name">Cycle #{idx + 1} ({cyc.length})</span>
                    <span class="meta">{cyc.map((id) => id.split('::').pop()).join(' ↔ ')}</span>
                  </button>
                </li>
              {:else}
                <li class="muted">No circular call cycles detected.</li>
              {/each}
            </ul>
          </section>
        {:else if sidebarTab === 'dead'}
          <section>
            <h3>Unreferenced (fan-in = 0)</h3>
            <ul class="list">
              {#each deadSymbols.slice(0, 80) as sym}
                <li>
                  <button
                    class="list-btn"
                    class:active={selectedId === sym.id}
                    onclick={() => {
                      if (viewMode !== 'symbols') switchView('symbols');
                      selectNode(sym);
                    }}
                  >
                    <span class="sym-name">{sym.name}</span>
                    <span class="meta">{sym.file.split('/').pop()}</span>
                  </button>
                </li>
              {:else}
                <li class="muted">All functions are referenced.</li>
              {/each}
            </ul>
          </section>
        {:else}
          <section>
            <div class="impact-hdr">
              <h3>Blast Radius</h3>
              {#if impactData}
                <button class="clear-btn" onclick={() => (impactData = null)}>Clear</button>
              {/if}
            </div>
            {#if !impactData}
              <p class="muted">
                {STATIC_MODE
                  ? 'Select any node and click "Trace Upstream Blast Radius" to see everything that would be affected by changing it.'
                  : 'Click "Impact" in the top bar for git diff, or "Blast Radius" on any node.'}
              </p>
            {:else}
              {#if impactData.risk}
                <div class="risk risk-{impactData.risk.level.toLowerCase()}">
                  <strong>Risk: {impactData.risk.level}</strong>
                  {#if impactData.risk.reasons?.length}
                    <ul>
                      {#each impactData.risk.reasons as r}<li>{r}</li>{/each}
                    </ul>
                  {/if}
                </div>
              {/if}
              <p class="impact-meta">
                {impactData.source} · {impactData.summary.changed_symbol_count} changed ·
                {impactData.summary.impacted_symbol_count} upstream ·
                {impactData.summary.entrypoint_count} entrypoints
              </p>
              {#if impactByFolder.length > 1}
                <h4>Where it lands</h4>
                <ul class="folder-bars">
                  {#each impactByFolder as [dir, cnt]}
                    <li>
                      <span class="fb-name" title={dir}>{dir}</span>
                      <span class="fb-bar" style:width={`${Math.max(6, (cnt / impactByFolder[0][1]) * 100)}%`}></span>
                      <span class="fb-num">{cnt}</span>
                    </li>
                  {/each}
                </ul>
              {/if}
              {#if (impactData.impacted_symbols?.length || 0) > IMPACT_DRAW_LIMIT && viewMode === 'symbols'}
                <p class="muted">The graph draws the {IMPACT_DRAW_LIMIT} closest callers; the full list is below.</p>
              {/if}
              {#if impactData.affected_entrypoints?.length}
                <h4>Entrypoints ({impactData.affected_entrypoints.length})</h4>
                <ul class="list">
                  {#each impactData.affected_entrypoints.slice(0, 20) as ep}
                    <li>
                      <button class="list-btn" onclick={() => {
                        if (viewMode !== 'symbols') switchView('symbols');
                        const found = graph.nodes.find((n) => n.id === ep.id);
                        if (found) selectNode(found);
                      }}>
                        <span class="sym-name">{ep.name}</span>
                        <span class="meta">hop {ep.hop}</span>
                      </button>
                    </li>
                  {/each}
                </ul>
              {/if}
              <h4>Upstream Callers ({impactData.impacted_symbols?.length || 0})</h4>
              <ul class="list">
                {#each (impactData.impacted_symbols || []).slice(0, 40) as sym}
                  <li>
                    <button class="list-btn" onclick={() => {
                      if (viewMode !== 'symbols') switchView('symbols');
                      const found = graph.nodes.find((n) => n.id === sym.id);
                      if (found) selectNode(found);
                    }}>
                      <span class="sym-name">{sym.name}</span>
                      <span class="meta">hop {sym.hop}</span>
                    </button>
                  </li>
                {:else}
                  <li class="muted">No upstream callers found.</li>
                {/each}
              </ul>
            {/if}
          </section>
        {/if}

        <section>
          <h3>Visible ({visibleNodes.length})</h3>
          <ul class="list">
            {#each visibleNodes.slice(0, 80) as node}
              <li>
                <button
                  class="list-btn"
                  class:active={selectedId === node.id}
                  onclick={() => selectNode(node)}
                >
                  <span class="dot" style:background={LANG_COLORS[node.language] || '#94a3b8'}></span>
                  <span class="sym-name">{node.name}</span>
                  <span class="meta">{node.kind === 'folder' ? node.docstring : node.file.split('/').pop()}</span>
                </button>
              </li>
            {/each}
          </ul>
        </section>
      {/if}
    </aside>

    <div
      class="splitter"
      role="separator"
      aria-orientation="vertical"
      aria-label="Resize the left panel (double-click to reset)"
      class:active={resizing === 'sidebar'}
      onpointerdown={(e) => startResize(e, 'sidebar')}
      onpointermove={onResizeMove}
      onpointerup={endResize}
      onpointercancel={endResize}
      ondblclick={() => resetPanel('sidebar')}
    ></div>

    <div
      class="canvas-wrap"
      class:panning={draggingCanvas}
      role="application"
      aria-label="Interactive call graph canvas"
      bind:this={canvasEl}
      onwheel={onWheel}
      onpointerdown={onCanvasPointerDown}
      oncontextmenu={(e) => e.preventDefault()}
      onauxclick={(e) => e.preventDefault()}
    >
      {#if loading && !graph}
        <div class="center-msg">Scanning repository...</div>
      {:else if error}
        <div class="center-msg err">{error}</div>
      {:else if visibleNodes.length === 0}
        <div class="center-msg">No matching symbols found.</div>
      {:else}
        <svg class="graph-svg" bind:this={svgEl}>
          <defs>
            <marker
              id="arrow"
              viewBox="0 0 10 10"
              refX="18"
              refY="5"
              markerWidth="6"
              markerHeight="6"
              orient="auto-start-reverse"
            >
              <path d="M 0 1 L 10 5 L 0 9 z" fill="#64748b" />
            </marker>
            <marker
              id="arrow-active"
              viewBox="0 0 10 10"
              refX="18"
              refY="5"
              markerWidth="7"
              markerHeight="7"
              orient="auto-start-reverse"
            >
              <path d="M 0 1 L 10 5 L 0 9 z" fill="#38bdf8" />
            </marker>
            <marker
              id="arrow-path"
              viewBox="0 0 10 10"
              refX="18"
              refY="5"
              markerWidth="7"
              markerHeight="7"
              orient="auto-start-reverse"
            >
              <path d="M 0 1 L 10 5 L 0 9 z" fill="#22c55e" />
            </marker>
            <marker
              id="arrow-cycle"
              viewBox="0 0 10 10"
              refX="18"
              refY="5"
              markerWidth="7"
              markerHeight="7"
              orient="auto-start-reverse"
            >
              <path d="M 0 1 L 10 5 L 0 9 z" fill="#f97316" />
            </marker>
            <marker
              id="arrow-impact"
              viewBox="0 0 10 10"
              refX="18"
              refY="5"
              markerWidth="7"
              markerHeight="7"
              orient="auto-start-reverse"
            >
              <path d="M 0 1 L 10 5 L 0 9 z" fill="#ef4444" />
            </marker>
          </defs>

          <g transform={`translate(${pan.x}, ${pan.y}) scale(${zoom})`}>
            {#each visibleEdges as edge}
              {@const a = posOf(edge.source)}
              {@const b = posOf(edge.target)}
              {#if a && b}
                {@const inPath = pathEdgeSet.has(`${edge.source}->${edge.target}`)}
                {@const inCycle = cycleNodeSet.has(edge.source) && cycleNodeSet.has(edge.target)}
                {@const inImpact = (impactSeedSet.has(edge.source) || impactUpstreamSet.has(edge.source)) && (impactSeedSet.has(edge.target) || impactUpstreamSet.has(edge.target))}
                {@const active = inPath || inCycle || inImpact || selectedId === edge.source || selectedId === edge.target}
                <line
                  x1={a.x}
                  y1={a.y}
                  x2={b.x}
                  y2={b.y}
                  stroke={inPath ? '#22c55e' : inImpact ? '#ef4444' : inCycle ? '#f97316' : active ? '#38bdf8' : '#334155'}
                  stroke-width={inPath || inCycle || inImpact
                    ? 2.8
                    : active
                      ? 2.2
                      : viewMode === 'folders'
                        ? Math.min(7, 1 + Math.log2(edge.call_count || 1) * 0.8)
                        : 1.2}
                  stroke-opacity={(selectedId || highlightedCycle || impactData) && !active ? 0.18 : 0.88}
                  marker-end={inPath ? 'url(#arrow-path)' : inImpact ? 'url(#arrow-impact)' : inCycle ? 'url(#arrow-cycle)' : active ? 'url(#arrow-active)' : 'url(#arrow)'}
                />
              {/if}
            {/each}

            {#each visibleNodes as node}
              {@const p = posOf(node.id) || { x: 0, y: 0 }}
              {@const isSel = selectedId === node.id}
              {@const inCycle = cycleNodeSet.has(node.id)}
              {@const isSeed = impactSeedSet.has(node.id)}
              {@const isUp = impactUpstreamSet.has(node.id)}
              {@const color = LANG_COLORS[node.language] || '#94a3b8'}
              <g
                data-node-id={node.id}
                role="button"
                tabindex="0"
                aria-label={node.name}
                transform={`translate(${p.x}, ${p.y})`}
                class="node-group"
                onpointerdown={(e) => onNodePointerDown(e, node.id)}
                onclick={() => { if (!didDrag) selectNode(node); }}
                onkeydown={(e) => { if (e.key === 'Enter' || e.key === ' ') selectNode(node); }}
              >
                <title>{node.file} :: {node.name} (L{node.start_line}-{node.end_line})</title>
                <!-- invisible 24px-radius hit area: easy to tap on phones without bigger dots -->
                <circle r={Math.max(24, 18 / zoom)} fill="rgba(0,0,0,0)" />
                <circle
                  r={isSel ? 16 : 11 + Math.min(8, node.fan_in + node.fan_out)}
                  fill={isSeed ? '#450a0a' : isUp ? '#451a03' : '#0f172a'}
                  stroke={isSel ? '#f8fafc' : isSeed ? '#ef4444' : isUp ? '#f59e0b' : inCycle ? '#f97316' : color}
                  stroke-width={isSel || inCycle || isSeed || isUp ? 3 : 2}
                />
                {#if egoLayout || zoom >= 1.15 || isSel || inCycle || isSeed || neighborSet.has(node.id) || viewMode === 'folders' || (rankIndex.get(node.id) ?? 999) < 40}
                  <text y="26" text-anchor="middle" class="node-label" class:label-strong={isSel || Boolean(egoLayout)}>
                    {node.name.length > 26 ? node.name.slice(0, 24) + '…' : node.name}
                  </text>
                {/if}
              </g>
            {/each}
          </g>
        </svg>
        <div class="zoom-ctl" aria-label="Zoom">
          <button onclick={() => zoomButton(1.25)} aria-label="Zoom in">+</button>
          <button onclick={() => zoomButton(0.8)} aria-label="Zoom out">−</button>
          <button onclick={() => fitToView(visibleNodes)} aria-label="Fit to screen">⤢</button>
        </div>
      {/if}
    </div>

    <div
      class="splitter"
      role="separator"
      aria-orientation="vertical"
      aria-label="Resize the right panel (double-click to reset)"
      class:active={resizing === 'inspector'}
      onpointerdown={(e) => startResize(e, 'inspector')}
      onpointermove={onResizeMove}
      onpointerup={endResize}
      onpointercancel={endResize}
      ondblclick={() => resetPanel('inspector')}
    ></div>

    <aside class="inspector">
      {#if selectedNode}
        <div class="insp-header">
          <button class="sheet-close" aria-label="Close details" onclick={() => { selectedId = null; snippet = null; focusOnly = false; }}>×</button>
          <span class="badge" style:background={LANG_COLORS[selectedNode.language] || '#475569'}>
            {selectedNode.language}
          </span>
          <h2>{selectedNode.name}</h2>
          <p class="file-loc">{selectedNode.file}:{selectedNode.start_line}-{selectedNode.end_line}</p>
          {#if selectedNode.complexity}
            <p class="meta-line">
              Complexity <strong class:hot={selectedNode.complexity >= 10}>{selectedNode.complexity}</strong>
              · called from {selectedNode.fan_in} · calls {selectedNode.fan_out}
            </p>
          {/if}
          {#if egoLayout && (egoLayout.hidden.callers || egoLayout.hidden.callees)}
            <p class="muted">Focus view shows the most connected neighbours; {egoLayout.hidden.callers} more callers and {egoLayout.hidden.callees} more callees are listed below.</p>
          {/if}
          {#if selectedNode.docstring}
            <p class="doc">{selectedNode.docstring}</p>
          {/if}
          {#if viewMode === 'files'}
            <button
              class="drill-btn"
              onclick={() => {
                const filePath = selectedNode.file;
                switchView('symbols');
                search = filePath;
              }}
            >
              Drill into file symbols →
            </button>
          {:else if viewMode === 'folders'}
            <button
              class="drill-btn"
              onclick={() => {
                const folderPath = selectedNode.id === '(root)' ? '' : selectedNode.id + '/';
                switchView('files');
                search = folderPath;
              }}
            >
              Explore folder files →
            </button>
          {/if}
          {#if impactData?.risk && impactSeedSet.has(selectedNode.id)}
            <div class="risk risk-{impactData.risk.level.toLowerCase()}">
              <strong>Risk: {impactData.risk.level}</strong> · {impactData.summary.impacted_symbol_count} callers ·
              {impactData.summary.entrypoint_count} entrypoints · {impactData.summary.test_count} tests
            </div>
          {/if}
          {#if viewMode !== 'folders'}
            <button
              class="drill-btn impact-action"
              onclick={() => loadImpact(viewMode === 'files' ? { file: selectedNode.file } : { symbol: selectedNode.id })}
            >
              Trace Upstream Blast Radius →
            </button>
          {/if}
        </div>

        <div class="path-box">
          <h4>Path Finder</h4>
          <select bind:value={pathTargetId} class="full-sel">
            <option value="">Select target to trace path...</option>
            {#each pathOptions as n}
              <option value={n.id}>{n.name} ({n.file.split('/').pop()})</option>
            {/each}
          </select>
          {#if shortestPath && shortestPath.length > 0}
            <p class="path-ok">
              Path ({shortestPath.length - 1} hops):
              {shortestPath.map((id) => id.split('::').pop().split('/').pop()).join(' → ')}
            </p>
          {:else if shortestPath && shortestPath.length === 0}
            <p class="muted">No directed call path found.</p>
          {/if}
        </div>

        <div class="rel-grid">
          <div>
            <h4>Callers ({selectedCallers.length})</h4>
            <div class="chips">
              {#each selectedCallers as c}
                <button class="chip in" title={c.name} onclick={() => selectNode(c)}>{c.name}</button>
              {:else}
                <span class="muted">None</span>
              {/each}
            </div>
          </div>
          <div>
            <h4>Calls ({selectedCallees.length})</h4>
            <div class="chips">
              {#each selectedCallees as c}
                <button class="chip out" title={c.name} onclick={() => selectNode(c)}>{c.name}</button>
              {:else}
                <span class="muted">None</span>
              {/each}
            </div>
          </div>
        </div>

        <div class="code-box">
          <h4>Source Preview</h4>
          {#if selectedNode.kind === 'folder'}
            <p class="muted">Folder cluster — click "Explore folder files" above to inspect files.</p>
          {:else if snippetLoading}
            <p class="muted">Loading source...</p>
          {:else if snippet}
            <pre><code>{snippet.content}</code></pre>
          {:else if STATIC_MODE && siteMeta.source_url}
            <a
              class="drill-btn"
              href={`${siteMeta.source_url.replace(/\/$/, '')}/${selectedNode.file}#L${selectedNode.start_line}-L${selectedNode.end_line}`}
              target="_blank"
              rel="noopener"
            >
              View source on GitHub ↗
            </a>
          {:else}
            <p class="muted">Source unavailable.</p>
          {/if}
        </div>
      {:else}
        <div class="empty-insp">
          <h3>Start here</h3>
          {#if graph}
            <div class="start-list">
              {#if viewMode !== 'symbols'}
                <button class="start-btn" onclick={() => switchView('symbols')}>
                  <strong>Open the function map</strong>
                  <span>See who calls what. Pick any function to focus on its callers and callees.</span>
                </button>
              {/if}
              {#if filteredHubs[0] && viewMode === 'symbols'}
                <button class="start-btn" onclick={() => selectNode(filteredHubs[0])}>
                  <strong>Explore the busiest function: {filteredHubs[0].name}</strong>
                  <span>Called from {filteredHubs[0].fan_in} places. Changing it affects the most code.</span>
                </button>
              {/if}
              {#if filteredHubs[0] && viewMode === 'symbols'}
                <button class="start-btn" onclick={async () => { await selectNode(filteredHubs[0]); loadImpact({ symbol: filteredHubs[0].id }); }}>
                  <strong>What breaks if it changes?</strong>
                  <span>Trace the blast radius and get a risk level with reasons.</span>
                </button>
              {/if}
              {#if graph.cycles.length}
                <button class="start-btn" onclick={() => { if (viewMode !== 'symbols') switchView('symbols'); sidebarTab = 'cycles'; highlightedCycle = graph.cycles[0]; }}>
                  <strong>See circular dependency #1 of {graph.cycles.length}</strong>
                  <span>Functions that call each other in a loop are hard to change safely.</span>
                </button>
              {/if}
              {#if deadSymbols.length}
                <button class="start-btn" onclick={() => (sidebarTab = 'dead')}>
                  <strong>Review {deadSymbols.length} unreferenced functions</strong>
                  <span>Nothing calls them. Candidates for deletion; check dynamic use first.</span>
                </button>
              {/if}
            </div>
          {/if}
          <p class="muted">Scroll to zoom. Drag the background, or hold the right mouse button (or Ctrl + left click) anywhere to pan. Drag the panel edges to resize them. Labels appear as you zoom in.</p>
        </div>
      {/if}
    </aside>
  </main>
</div>

<style>
  :global(body) {
    margin: 0;
    background: #020617;
    color: #e2e8f0;
    font-family: Inter, ui-sans-serif, system-ui, -apple-system, sans-serif;
  }

  .shell {
    display: flex;
    flex-direction: column;
    height: 100vh;
    overflow: hidden;
  }

  .topbar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 0.5rem;
    padding: 0.5rem 0.75rem;
    background: #0f172a;
    border-bottom: 1px solid #1e293b;
  }

  .brand {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    flex-shrink: 0;
  }

  .logo {
    color: #38bdf8;
    font-size: 1.3rem;
  }

  .root-path {
    display: block;
    font-size: 0.72rem;
    color: #94a3b8;
    max-width: 145px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .stats {
    display: flex;
    gap: 0.35rem;
    font-size: 0.74rem;
    flex-shrink: 0;
  }

  .stats span {
    background: #1e293b;
    padding: 0.2rem 0.45rem;
    border-radius: 999px;
    color: #cbd5e1;
    white-space: nowrap;
  }

  .stats .warn {
    background: #7c2d12;
    color: #fed7aa;
  }

  .stats .health {
    background: #14532d;
    color: #bbf7d0;
  }

  .controls {
    display: flex;
    align-items: center;
    gap: 0.35rem;
    flex-wrap: nowrap;
    min-width: 0;
  }

  .seg,
  .tabs {
    display: flex;
    background: #020617;
    border: 1px solid #334155;
    border-radius: 6px;
    overflow: hidden;
    flex-shrink: 0;
  }

  .tabs {
    margin-bottom: 0.65rem;
  }

  .seg button,
  .tabs button {
    border: none;
    border-radius: 0;
    background: transparent;
    padding: 0.3rem 0.45rem;
    font-size: 0.74rem;
  }

  .tabs button {
    flex: 1;
  }

  .seg button.seg-active,
  .tabs button.tab-active {
    background: #1e293b;
    color: #38bdf8;
  }

  input[type='search'],
  select,
  button {
    background: #1e293b;
    color: #f8fafc;
    border: 1px solid #334155;
    border-radius: 6px;
    padding: 0.3rem 0.48rem;
    font-size: 0.76rem;
    white-space: nowrap;
  }

  input[type='search'] {
    width: 145px;
    min-width: 90px;
  }

  button {
    cursor: pointer;
  }

  button:hover:not(:disabled) {
    border-color: #38bdf8;
  }

  .toggle {
    display: flex;
    align-items: center;
    gap: 0.25rem;
    font-size: 0.74rem;
    color: #cbd5e1;
    white-space: nowrap;
  }

  .workspace {
    display: grid;
    grid-template-columns: var(--sidebar-w, 250px) 6px minmax(0, 1fr) 6px var(--inspector-w, 340px);
    flex: 1;
    min-height: 0;
  }

  .sidebar,
  .inspector {
    background: #0b1120;
    border-right: 1px solid #1e293b;
    padding: 0.75rem;
    min-width: 0;
    overflow-y: auto;
    overflow-x: hidden;
  }

  .inspector {
    border-right: none;
    border-left: 1px solid #1e293b;
  }

  h3,
  h4 {
    margin: 0.4rem 0;
    font-size: 0.74rem;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    color: #94a3b8;
  }

  .list {
    list-style: none;
    padding: 0;
    margin: 0 0 1rem 0;
  }

  .list-btn {
    width: 100%;
    display: flex;
    align-items: center;
    gap: 0.4rem;
    text-align: left;
    background: transparent;
    border: none;
    padding: 0.32rem 0.4rem;
    border-radius: 5px;
    font-size: 0.8rem;
  }

  .list-btn:hover,
  .list-btn.active {
    background: #1e293b;
  }

  .dot {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    flex-shrink: 0;
  }

  .sym-name {
    flex: 1;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .meta {
    font-size: 0.7rem;
    color: #64748b;
    max-width: 95px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .canvas-wrap {
    position: relative;
    overflow: hidden;
    background: radial-gradient(circle at center, #0f172a 0%, #020617 100%);
    cursor: grab;
  }

  .graph-svg {
    width: 100%;
    height: 100%;
    display: block;
  }

  .node-group {
    cursor: pointer;
    outline: none;
  }

  .node-label {
    fill: #cbd5e1;
    font-size: 11px;
    pointer-events: none;
    user-select: none;
  }

  .center-msg {
    display: grid;
    place-items: center;
    height: 100%;
    color: #94a3b8;
  }

  .center-msg.err {
    color: #f87171;
  }

  .badge {
    display: inline-block;
    font-size: 0.7rem;
    padding: 0.15rem 0.45rem;
    border-radius: 4px;
    color: #020617;
    font-weight: 700;
    text-transform: uppercase;
  }

  .insp-header h2 {
    margin: 0.4rem 0 0.2rem;
    font-size: 1.1rem;
    overflow-wrap: anywhere;
  }

  .file-loc {
    margin: 0;
    font-size: 0.78rem;
    color: #38bdf8;
    word-break: break-all;
  }

  .doc {
    font-size: 0.82rem;
    color: #cbd5e1;
    margin-top: 0.5rem;
  }

  .drill-btn {
    margin-top: 0.5rem;
    width: 100%;
    color: #38bdf8;
  }

  .path-box {
    margin-top: 0.85rem;
  }

  .full-sel {
    width: 100%;
  }

  .path-ok {
    font-size: 0.78rem;
    color: #86efac;
    margin: 0.4rem 0 0;
    word-break: break-word;
  }

  .rel-grid {
    display: grid;
    grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
    gap: 0.6rem;
    margin: 1rem 0;
  }

  .rel-grid > div {
    min-width: 0;
  }

  .chips {
    display: flex;
    flex-wrap: wrap;
    gap: 0.3rem;
    min-width: 0;
  }

  .chip {
    font-size: 0.75rem;
    padding: 0.2rem 0.45rem;
    border-radius: 4px;
    max-width: 100%;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .chip.in {
    border-color: #22c55e;
    color: #86efac;
  }

  .chip.out {
    border-color: #f59e0b;
    color: #fde68a;
  }

  .code-box pre {
    background: #020617;
    border: 1px solid #1e293b;
    border-radius: 6px;
    padding: 0.6rem;
    overflow-x: auto;
    font-size: 0.76rem;
    line-height: 1.45;
    max-height: 320px;
  }

  .empty-insp {
    padding: 1rem 0.25rem;
    font-size: 0.86rem;
    line-height: 1.5;
  }

  .muted {
    color: #64748b;
    font-size: 0.78rem;
  }

  .impact-btn {
    border-color: #ef4444;
    color: #fca5a5;
  }

  .impact-action {
    color: #fbbf24;
  }

  .impact-hdr {
    display: flex;
    align-items: center;
    justify-content: space-between;
  }

  .clear-btn {
    padding: 0.15rem 0.45rem;
    font-size: 0.7rem;
  }

  .impact-meta {
    margin: 0.25rem 0 0.6rem;
    font-size: 0.75rem;
    color: #fbbf24;
  }

  .made-with {
    color: #38bdf8;
    font-size: 0.78rem;
    text-decoration: none;
    border: 1px solid #1e3a5f;
    border-radius: 6px;
    padding: 0.3rem 0.55rem;
    white-space: nowrap;
  }

  a.drill-btn {
    display: inline-block;
    text-decoration: none;
    text-align: center;
  }

  /* Phones and narrow windows: stack graph, inspector and lists instead of three columns. */
  @media (max-width: 900px) {
    .shell {
      height: auto;
      min-height: 100vh;
      overflow: visible;
    }

    .topbar {
      flex-wrap: wrap;
    }

    .controls {
      flex-wrap: wrap;
      width: 100%;
    }

    .controls input[type='search'] {
      flex: 1 1 140px;
      min-width: 0;
    }

    .stats {
      flex-wrap: wrap;
      flex-shrink: 1;
      width: 100%;
      min-width: 0;
    }

    .brand {
      min-width: 0;
      max-width: 100%;
    }

    .workspace {
      display: flex;
      flex-direction: column;
    }

    .canvas-wrap {
      order: 1;
      height: 58vh;
      min-height: 320px;
      touch-action: none;
    }

    .inspector {
      order: 2;
      border-left: none;
      border-top: 1px solid #1e293b;
      max-height: none;
    }

    .sidebar {
      order: 3;
      border-right: none;
      border-top: 1px solid #1e293b;
      max-height: 60vh;
    }
  }

  .risk {
    border: 1px solid #334155;
    border-left-width: 4px;
    border-radius: 6px;
    padding: 0.45rem 0.6rem;
    margin: 0.4rem 0 0.6rem;
    font-size: 0.8rem;
    background: #0f172a;
  }
  .risk ul { margin: 0.3rem 0 0; padding-left: 1rem; color: #cbd5e1; }
  .risk-low, .risk-none { border-left-color: #22c55e; }
  .risk-medium { border-left-color: #eab308; }
  .risk-high { border-left-color: #f97316; }
  .risk-critical { border-left-color: #ef4444; }

  /* Presentation mode */
  .present .sidebar,
  .present .controls,
  .present .splitter {
    display: none;
  }
  .present .workspace {
    display: block;
    position: relative;
    height: 100%;
  }
  .present .canvas-wrap {
    position: absolute;
    inset: 0;
    height: auto;
    min-height: 0;
  }
  .present .inspector {
    position: absolute;
    left: 12px;
    right: 12px;
    bottom: 12px;
    max-height: 42%;
    max-width: 560px;
    margin: 0 auto;
    border: 1px solid #1e3a5f;
    border-radius: 14px;
    background: rgba(11, 17, 32, 0.94);
    box-shadow: 0 12px 40px rgba(0, 0, 0, 0.5);
  }
  .present .inspector:has(.empty-insp),
  .present .path-box,
  .present .code-box {
    display: none;
  }
  .present .node-label {
    font-size: 13px;
  }
  .present .shell,
  .shell.present {
    height: 100vh;
    overflow: hidden;
  }

  .label-strong {
    fill: #f8fafc;
    font-size: 12px;
    font-weight: 600;
  }
  .folder-bars {
    list-style: none;
    padding: 0;
    margin: 0.2rem 0 0.6rem;
    display: grid;
    gap: 0.25rem;
    font-size: 0.74rem;
  }
  .folder-bars li {
    display: grid;
    grid-template-columns: minmax(0, 1fr) 70px 34px;
    align-items: center;
    gap: 0.4rem;
  }
  .fb-name {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    color: #cbd5e1;
  }
  .fb-bar {
    height: 7px;
    border-radius: 4px;
    background: #ef4444;
    opacity: 0.75;
  }
  .fb-num {
    text-align: right;
    color: #94a3b8;
    font-variant-numeric: tabular-nums;
  }
  .start-list {
    display: grid;
    gap: 0.5rem;
    margin: 0.4rem 0 0.8rem;
  }
  .start-btn {
    text-align: left;
    background: #0f172a;
    border: 1px solid #1e293b;
    border-radius: 10px;
    padding: 0.6rem 0.7rem;
    color: #e2e8f0;
    cursor: pointer;
    display: grid;
    gap: 0.2rem;
  }
  .start-btn:hover,
  .start-btn:focus-visible {
    border-color: #38bdf8;
    outline: none;
  }
  .start-btn strong {
    font-size: 0.86rem;
  }
  .start-btn span {
    font-size: 0.76rem;
    color: #94a3b8;
  }

  .canvas-wrap {
    touch-action: none;
  }
  .zoom-ctl {
    position: absolute;
    right: 12px;
    bottom: 12px;
    display: flex;
    flex-direction: column;
    gap: 6px;
    z-index: 5;
  }
  .zoom-ctl button {
    width: 36px;
    height: 36px;
    border-radius: 10px;
    border: 1px solid #1e293b;
    background: rgba(15, 23, 42, 0.92);
    color: #e2e8f0;
    font-size: 1.05rem;
    cursor: pointer;
  }
  .zoom-ctl button:hover,
  .zoom-ctl button:focus-visible {
    border-color: #38bdf8;
    outline: none;
  }
  .more {
    display: contents;
  }
  .more-btn,
  .sheet-close {
    display: none;
  }

  /* Phones: one compact header row, options behind "More", details in a bottom sheet. */
  @media (max-width: 900px) {
    .stats .health,
    .stats .warn {
      order: -1;
    }
    .topbar {
      gap: 0.4rem;
      padding: 0.45rem 0.6rem;
    }
    .root-path {
      max-width: 60vw;
    }
    .stats {
      flex-wrap: nowrap;
      overflow-x: auto;
      scrollbar-width: none;
      font-size: 0.7rem;
    }
    .controls {
      gap: 0.4rem;
    }
    .controls .seg button,
    .controls input[type='search'],
    .more-btn,
    .more button,
    .more select,
    .more .made-with,
    .tabs button {
      min-height: 38px;
    }
    .more-btn {
      display: inline-flex;
      align-items: center;
      padding: 0 0.8rem;
    }
    .more {
      display: none;
    }
    .more.open {
      display: flex;
      flex-wrap: wrap;
      gap: 0.4rem;
      width: 100%;
    }
    .more .toggle {
      min-height: 38px;
      display: inline-flex;
      align-items: center;
      gap: 0.35rem;
      padding: 0 0.4rem;
    }
    .more .toggle input {
      width: 20px;
      height: 20px;
    }
    .canvas-wrap {
      height: 64vh;
    }
    .list-btn {
      min-height: 40px;
    }
    .chip {
      min-height: 32px;
    }
    .drill-btn,
    .full-sel {
      min-height: 40px;
    }
    a.drill-btn {
      display: inline-flex;
      align-items: center;
      justify-content: center;
    }
    .node-label {
      font-size: 12px;
    }
    .inspector:not(:has(.empty-insp)) {
      position: fixed;
      left: 0;
      right: 0;
      bottom: 0;
      max-height: 55vh;
      z-index: 30;
      border-top: 1px solid #1e3a5f;
      border-radius: 16px 16px 0 0;
      box-shadow: 0 -12px 40px rgba(0, 0, 0, 0.55);
      padding-bottom: calc(0.75rem + env(safe-area-inset-bottom, 0px));
    }
    .sheet-close {
      display: block;
      position: sticky;
      top: 0;
      margin-left: auto;
      width: 40px;
      height: 40px;
      border-radius: 50%;
      border: 1px solid #1e293b;
      background: #0f172a;
      color: #e2e8f0;
      font-size: 1.4rem;
      line-height: 1;
      float: right;
    }
  }

  .meta-line {
    margin: 0.2rem 0 0.4rem;
    font-size: 0.78rem;
    color: #94a3b8;
  }
  .meta-line strong {
    color: #e2e8f0;
  }
  .meta-line strong.hot {
    color: #fb923c;
  }

  .splitter {
    cursor: col-resize;
    background: #0b1120;
    border-left: 1px solid #1e293b;
    border-right: 1px solid #1e293b;
    touch-action: none;
    transition: background 0.15s;
  }
  .splitter:hover,
  .splitter.active {
    background: #1e3a5f;
  }
  .workspace.resizing {
    cursor: col-resize;
    user-select: none;
  }
  .canvas-wrap.panning {
    cursor: grabbing;
  }
  @media (max-width: 900px) {
    .splitter {
      display: none;
    }
  }
</style>
