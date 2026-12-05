// Urban Studio frontend (tools/urban_studio.py serves it and the /api it calls).

const $ = (selector, root = document) => root.querySelector(selector);

// Studio opened from another device (http://<simulation-host>:28090/): the
// URLs the API returns name this host as 127.0.0.1, which on that device is
// the device itself. Show them with the host the Studio page came from.
const LOOPBACK_HOSTS = new Set(["127.0.0.1", "localhost", "[::1]"]);
function forThisPage(url) {
  if (!url || LOOPBACK_HOSTS.has(location.hostname)) return url;
  try {
    const target = new URL(url);
    if (!LOOPBACK_HOSTS.has(target.hostname)) return url;
    target.hostname = location.hostname;
    return target.toString();
  } catch {
    return url;
  }
}
const el = (tag, attributes = {}, ...children) => {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attributes)) {
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (value !== undefined && value !== null && value !== false) node.setAttribute(key, value === true ? "" : value);
  }
  node.append(...children.filter((child) => child !== null && child !== undefined));
  return node;
};

async function api(method, path, body) {
  const response = await fetch(`/api/${path}`, {
    method,
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || `${response.status}`);
  return data;
}

const state = {
  assets: [],
  compositions: [],
  current: null, // { id, editable, composition }
  selected: 0,   // index of the selected vehicle in the placement views
  world: null,   // /api/worlds/<id> of the current Composition
  placement: null,
  map: null,
  view: "three",
  job: null,
  pollTimer: null,
  cities: null,      // /api/cities
  importToken: null, // the World import being uploaded (POST /api/cities/imports)
  cityTimer: null,
  rtfTimer: null,
  savedSnapshot: null, // snapshot() of state.current as last opened or saved; null if never saved
  scenarios: [],   // /api/scenarios (Car route scenarios)
  route: null,     // { id, editable, scenario } open in the Route tab
  routePoint: -1,  // selected route point
  routeMap: null,
};

// --- Composition identity shared by Compose and Simulation ----------------------------

const LAST_COMPOSITION_KEY = "urban-studio-composition";

function rememberComposition(id) {
  try { if (id) localStorage.setItem(LAST_COMPOSITION_KEY, id); } catch { /* storage may be unavailable */ }
}

function rememberedComposition() {
  try { return localStorage.getItem(LAST_COMPOSITION_KEY); } catch { return null; }
}

// The Composition a save writes: no placement-only fields, and no empty
// params / interactions that the editor adds while rendering.
function savedForm(composition) {
  const result = { ...composition, vehicles: composition.vehicles.map(withoutTransient) };
  if (!result.interactions?.length) delete result.interactions;
  for (const vehicle of result.vehicles) if (vehicle.params && !Object.keys(vehicle.params).length) delete vehicle.params;
  return result;
}

function snapshot(current) {
  return current ? JSON.stringify({ id: current.id, composition: savedForm(current.composition) }) : null;
}

// Simulation runs the saved file, so an edit in Compose is not used until saved.
const isDirty = () => Boolean(state.current) && snapshot(state.current) !== state.savedSnapshot;

// "Golf Cart×2・EAMS Hexa×1" (fleets count their drones).
function compositionMakeup(item) {
  const counts = new Map();
  for (const vehicle of item.vehicle_list || []) counts.set(vehicle.title, (counts.get(vehicle.title) || 0) + 1);
  for (const fleet of item.fleets || []) counts.set(fleet.title, (counts.get(fleet.title) || 0) + Number(fleet.count || 0));
  return [...counts].map(([title, count]) => `${title}×${count}`).join("・") || "車両なし";
}

const worldKindLabel = (kind) => (kind === "city" ? "City" : kind === "plain" ? "プレーン" : "未登録");

function compositionLabel(item) {
  return `${item.id} — ${item.world_title}（${worldKindLabel(item.world_kind)}）／${compositionMakeup(item)}${item.editable ? "" : "・例"}${
    item.available === false ? `・ないもの: ${item.missing.join("、")}` : ""}`;
}

// Point the Simulation selector at a Composition when it is listed (saved).
function selectRunComposition(id) {
  const select = $("#run-composition");
  if (id && [...select.options].some((option) => option.value === id)) select.value = id;
}

// Placement-only vehicle fields (the ground height under the vehicle) are
// prefixed with "_" and never saved.
const withoutTransient = (vehicle) =>
  Object.fromEntries(Object.entries(vehicle).filter(([key]) => !key.startsWith("_")));
const round2 = (value) => Math.round(value * 100) / 100;

const assetById = (id) => state.assets.find((asset) => asset.id === id);
const vehicles = () => state.assets.filter((asset) => asset.kind === "vehicle");
const worlds = () => state.assets.filter((asset) => asset.kind === "city" || asset.kind === "plain");
// A City whose City World receipt is gone is listed but cannot be selected.
const usableWorlds = () => worlds().filter((world) => world.available !== false);
const MISSING_RECEIPT = "receipt がありません（City World のジョブが削除されています）";

// --- Tabs ---------------------------------------------------------------------------

function showTab(name) {
  for (const button of document.querySelectorAll(".tabs button")) {
    button.setAttribute("aria-selected", String(button.dataset.tab === name));
  }
  for (const section of document.querySelectorAll(".tab")) section.hidden = section.id !== `tab-${name}`;
  try { localStorage.setItem("urban-studio-tab", name); } catch { /* storage may be unavailable */ }
  if (name === "simulation") {
    // Follow the Composition open in Compose, so Simulation never runs a different one by surprise.
    selectRunComposition(state.current?.id);
    renderUnsavedNotice();
    refreshRunPlan();
    pollRtf();
  }
  if (name === "city") { pollCities(); loadCache(); }
  if (name === "flight") {
    if (!state.flight) {
      const first = (state.flights || []).find((item) => item.world === state.current?.composition.world);
      if (first) openFlight(first.id); else newFlight();
    } else loadFlightWorld();
  }
  if (name === "route") {
    if (!state.route) {
      const first = state.scenarios.find((item) => item.world === state.current?.composition.world);
      if (first) openRoute(first.id); else newRoute();
    } else loadRouteWorld();
  }
}

// --- Assets and City ----------------------------------------------------------------

function assetCard(preview, title, meta) {
  return el("div", { class: "asset-card" }, preview,
    el("div", { class: "asset-card-body" },
      el("div", { class: "asset-card-title" }, title),
      el("div", { class: "asset-card-meta" }, ...meta.map((line) => el("div", {}, line)))));
}

async function mountAssetPreviews(items) {
  const previews = await import("./asset_preview.js");
  for (const [container, asset] of items) {
    try {
      if (asset.kind === "vehicle") {
        if (!asset.preview) previews.showPreviewMessage(container, "プレビューなし");
        else await previews.mountVehiclePreview(container, await api("GET", `assets/${asset.id}/preview`));
      } else if (asset.available === false) {
        previews.showPreviewMessage(container, MISSING_RECEIPT);
      } else {
        const info = await api("GET", `worlds/${asset.id}`);
        if (asset.kind === "city") {
          await previews.mountCityPreview(container, await api("GET", `worlds/${asset.id}/footprints`), info.half_extent_m, info.glb, info.glb_bytes);
        } else {
          await previews.mountWorldPreview(container, info.glb);
        }
      }
    } catch (error) {
      console.warn(`[Studio] preview of ${asset.id} failed:`, error);
      previews.showPreviewMessage(container, "プレビューを表示できません");
    }
  }
}

function renderAssets() {
  const previews = [];
  const preview = (asset) => {
    const container = el("div", { class: "asset-preview" });
    previews.push([container, asset]);
    return container;
  };
  $("#world-cards").replaceChildren(...worlds().map((world) => assetCard(preview(world),
    world.available === false ? `${world.title}（${MISSING_RECEIPT}）` : world.title,
    [el("code", {}, world.id), world.kind === "city" ? "City" : "プレーン"])));
  $("#vehicle-cards").replaceChildren(...vehicles().map((vehicle) => assetCard(preview(vehicle), vehicle.title, [
    el("code", {}, vehicle.id),
    `${vehicle.category} ・ ${vehicle.simulator}`,
    `制御: ${Object.keys(vehicle.controls).join(" / ")} ・ 地上高 ${vehicle.ground_clearance_m} m`,
  ])));
  mountAssetPreviews(previews);
  const worldSelect = $("#world-select");
  const groups = [["City", "city"], ["プレーン", "plain"]].map(([label, kind]) => el("optgroup", { label },
    ...usableWorlds().filter((world) => world.kind === kind).map((world) => el("option", { value: world.id }, `${world.title} (${world.id})`))));
  worldSelect.replaceChildren(...groups);
  // A fleet-capable Asset is added as a fleet (many drones in a grid).
  $("#add-asset").replaceChildren(...vehicles().map((vehicle) => el("option", { value: vehicle.id }, vehicle.title)));
}

// --- Cities (made by Environment Studio) -----------------------------------------------

function registrationText(job) {
  const registration = job.registration;
  if (!job.ready) return ["書き出し中", ""];
  if (job.registered && (!registration || registration.state === "succeeded")) return ["登録済み", "ok"];
  if (!registration) return ["未登録", ""];
  if (registration.state === "running") {
    const progress = registration.progress;
    const detail = progress?.percent !== undefined ? ` ${Math.round(progress.percent)}%`
      : progress?.elapsed_sec !== undefined ? ` ${progress.elapsed_sec} 秒経過` : "";
    return [`登録中（高さモデルを準備中${detail}）`, ""];
  }
  return registration.state === "succeeded" ? ["登録済み", "ok"] : [`登録できませんでした（終了コード ${registration.exit_code}）`, "error"];
}

function renderCities() {
  const cities = state.cities;
  if (!cities) return;
  renderWorldTable(cities);

  const studio = cities.environment_studio;
  const busy = studio.job?.state === "running";
  $("#city-new").disabled = busy;
  $("#city-new").textContent = studio.running ? "Environment Studio を開く" : "Environment Studio で作る";
  $("#city-stop").hidden = !studio.running;
  const status = $("#city-web-status");
  if (busy) setStatus(status, studio.job.command === "start" ? "Environment Studio を準備・起動しています…" : "Environment Studio を停止しています…");
  else if (studio.running && !studio.writes_here) setStatus(status, `Environment Studio は起動していますが、書き出し先が urban の受け取りフォルダではありません（${studio.export_dir || "なし"}）。停止してから「Environment Studio で作る」で起動し直してください。`, "error");
  else if (studio.running) setStatus(status, `Environment Studio は起動中です: ${studio.url}`, "ok");
  else if (studio.job?.state === "failed") setStatus(status, `Environment Studio の${studio.job.command === "start" ? "起動" : "停止"}に失敗しました（終了コード ${studio.job.exit_code}）`, "error");
  else setStatus(status, "");
  const log = $("#city-web-log");
  log.hidden = !studio.job || (studio.job.state === "succeeded" && !busy);
  if (studio.job) log.textContent = studio.job.lines.join("\n");
}

// --- World import (a City World job made by another tool) --------------------------------

function importRegistrationText(item) {
  const registration = item.registration;
  if (registration?.state === "running") return ["登録中（高さモデルを準備中）", ""];
  if (item.registered) return ["登録済み", "ok"];
  if (registration?.state === "failed") return [`登録できませんでした（終了コード ${registration.exit_code}）`, "error"];
  return ["未登録", ""];
}

// One list of the Worlds, whichever way they came: written by Environment
// Studio, imported from a file, or registered from the command line.
function worldStateCell(text, kind, registration) {
  const cell = el("td", { class: `city-state ${kind}` }, text);
  if (kind === "error" && registration) {
    cell.append(el("details", {}, el("summary", {}, "出力"), el("pre", {}, registration.lines.slice(-20).join("\n"))));
  }
  return cell;
}

function renderWorldTable(cities) {
  const registered = cities.cities || [];
  const covered = new Set();
  const rows = [];
  const missing = (city) => city && city.available === false;
  for (const job of cities.jobs) {
    const city = registered.find((item) => item.receipt === job.receipt);
    if (city) covered.add(city.id);
    const [text, kind] = missing(city) ? [MISSING_RECEIPT, "error"] : registrationText(job);
    rows.push(el("tr", {}, el("td", {}, el("code", {}, city?.id || job.id)), el("td", {}, city?.title || job.title),
      el("td", {}, "Environment Studio"), worldStateCell(text, kind, job.registration),
      el("td", { class: "hint" }, "Environment Studio 側で消す")));
  }
  for (const item of cities.imports || []) {
    const city = registered.find((entry) => entry.id === item.id && entry.receipt === item.receipt);
    if (city) covered.add(city.id);
    const [text, kind] = importRegistrationText(item);
    rows.push(el("tr", {}, el("td", {}, el("code", {}, item.id)), el("td", {}, item.title),
      el("td", {}, "取り込み"), worldStateCell(text, kind, item.registration),
      el("td", {}, el("button", {
        class: "secondary",
        disabled: item.registration?.state === "running",
        onclick: () => deleteImport(item),
      }, "削除"))));
  }
  for (const city of registered.filter((item) => !covered.has(item.id))) {
    rows.push(el("tr", {}, el("td", {}, el("code", {}, city.id)), el("td", {}, city.title),
      el("td", {}, "コマンドで登録"),
      city.available ? worldStateCell("登録済み", "ok") : worldStateCell(MISSING_RECEIPT, "error"),
      el("td", { class: "hint" }, "urban_assets.py unregister-city")));
  }
  $("#world-table tbody").replaceChildren(...(rows.length ? rows
    : [el("tr", {}, el("td", { colspan: 5, class: "hint" }, "World はまだありません。上のボタンで作るか取り込んでください"))]));
}

function showImportProblems(problems) {
  const list = $("#import-problems");
  list.hidden = !problems?.length;
  list.replaceChildren(...(problems || []).filter((problem) => problem.severity === "error")
    .map((problem) => el("li", {}, `${problem.where}: ${problem.message}`)));
}

async function upload(method, path, body, contentType) {
  const response = await fetch(`/api/${path}`, { method, headers: { "Content-Type": contentType }, body });
  const data = await response.json();
  if (!response.ok) {
    const error = new Error(data.error || `${response.status}`);
    error.problems = data.problems;
    error.keep = data.keep;
    throw error;
  }
  return data;
}

function resetImport() {
  state.importToken = null;
  $("#import-form").hidden = true;
  $("#import-zip").disabled = false;
  $("#import-folder").disabled = false;
}

async function startImport(send) {
  const status = $("#import-status");
  showImportProblems([]);
  if (state.importToken) await api("DELETE", `cities/imports/${state.importToken}`).catch(() => {});
  resetImport();
  $("#import-zip").disabled = true;
  $("#import-folder").disabled = true;
  try {
    const { token } = await api("POST", "cities/imports", {});
    state.importToken = token;
    const found = await send(token, status);
    $("#import-id").value = found.id;
    $("#import-title").value = found.title;
    $("#import-form").hidden = false;
    setStatus(status, `受け取りました（${found.files} ファイル、${formatBytes(found.bytes)}）。ID と名前を確かめて「検査して登録」を押してください。`);
  } catch (error) {
    if (state.importToken) await api("DELETE", `cities/imports/${state.importToken}`).catch(() => {});
    resetImport();
    setStatus(status, error.message, "error");
    showImportProblems(error.problems);
  } finally {
    $("#import-zip").disabled = false;
    $("#import-folder").disabled = false;
  }
}

function importZip(file) {
  return startImport((token, status) => {
    setStatus(status, `${file.name} を送っています…`);
    return upload("POST", `cities/imports/${token}/zip?name=${encodeURIComponent(file.name)}`, file, "application/zip");
  });
}

function importFolder(files) {
  return startImport(async (token, status) => {
    let sent = 0;
    for (const file of files) {
      setStatus(status, `フォルダを送っています… ${sent + 1} / ${files.length}`);
      await upload("PUT", `cities/imports/${token}/files?path=${encodeURIComponent(file.webkitRelativePath || file.name)}`,
        file, "application/octet-stream");
      sent += 1;
    }
    return api("GET", `cities/imports/${token}`);
  });
}

async function finishImport() {
  const status = $("#import-status");
  const token = state.importToken;
  if (!token) return;
  showImportProblems([]);
  $("#import-finish").disabled = true;
  setStatus(status, "検査しています…");
  try {
    const result = await upload("POST", `cities/imports/${token}/finish`,
      JSON.stringify({ id: $("#import-id").value.trim(), title: $("#import-title").value.trim() }), "application/json");
    resetImport();
    setStatus(status, `「${result.title}」（${result.id}）を取り込みました。登録しています…`, "ok");
    pollCities();
  } catch (error) {
    // An id already in use keeps the upload: change it and press again.
    if (!error.keep) resetImport();
    setStatus(status, error.message, "error");
    showImportProblems(error.problems);
  } finally {
    $("#import-finish").disabled = false;
  }
}

async function cancelImport() {
  if (state.importToken) await api("DELETE", `cities/imports/${state.importToken}`).catch(() => {});
  resetImport();
  setStatus($("#import-status"), "");
  showImportProblems([]);
}

async function deleteImport(item) {
  if (!window.confirm(`取り込んだ World「${item.title}」（${item.id}）の登録を外し、Urban 側のコピーを削除しますか？\n元のファイルには触れません。`)) return;
  try {
    await api("DELETE", `cities/imported/${encodeURIComponent(item.id)}`);
    setStatus($("#import-status"), `「${item.title}」を削除しました。`, "ok");
  } catch (error) {
    setStatus($("#import-status"), error.message, "error");
  }
  pollCities();
}

async function pollCities() {
  clearTimeout(state.cityTimer);
  try {
    const previous = state.cities;
    state.cities = await api("GET", "cities");
    // A registration that finished, or a City unregistered because its job was removed: reload the catalog.
    const ids = (value) => (value?.cities || []).map((city) => `${city.id}:${city.receipt}`).join("|");
    if (previous && ids(previous) !== ids(state.cities)) {
      state.assets = await api("GET", "assets");
      renderAssets();
    }
    renderCities();
  } catch (error) {
    setStatus($("#city-web-status"), error.message, "error");
  }
  const busy = state.cities?.environment_studio.job?.state === "running"
    || state.cities?.jobs.some((job) => job.registration?.state === "running")
    || state.cities?.imports?.some((item) => item.registration?.state === "running");
  const visible = !$("#tab-city").hidden;
  state.cityTimer = setTimeout(pollCities, busy || visible ? 2000 : 10000);
}

async function newCity() {
  const studio = state.cities?.environment_studio;
  if (studio?.running && studio.writes_here) {
    window.open(studio.url, "_blank");
    return;
  }
  // Open the tab now, inside the click, so a popup blocker allows it.
  const tab = window.open("", "_blank");
  tab?.document.write("<p style='font-family: sans-serif'>Environment Studio を準備・起動しています（初回は数分）…</p>");
  try {
    const job = await api("POST", "cities/environment-studio/start");
    pollCities();
    const finished = await waitForJob(job.id);
    await pollCities();
    const url = forThisPage(state.cities.environment_studio.url);
    if (finished.state === "succeeded" && state.cities.environment_studio.running) {
      if (tab) tab.location.href = url;
      else window.open(url, "_blank");
    } else {
      tab?.close();
    }
  } catch (error) {
    tab?.close();
    setStatus($("#city-web-status"), error.message, "error");
  }
}

async function stopEnvironmentStudio() {
  try {
    const job = await api("POST", "cities/environment-studio/stop");
    pollCities();
    await waitForJob(job.id);
  } catch (error) {
    setStatus($("#city-web-status"), error.message, "error");
  }
  pollCities();
}

// --- Caches ------------------------------------------------------------------------------

function formatBytes(value) {
  const units = ["B", "KiB", "MiB", "GiB"];
  let size = value;
  let unit = 0;
  while (size >= 1024 && unit < units.length - 1) { size /= 1024; unit += 1; }
  return unit === 0 ? `${size} B` : `${size.toFixed(1)} ${units[unit]}`;
}

function renderCache() {
  const cache = state.cache;
  if (!cache) return;
  const urban = cache.urban;
  const height = urban.world_height;
  const plain = urban.plain_world;
  const sum = (entries, removable) => entries.reduce((total, entry) => total + (removable && !entry.remove ? 0 : entry.size_bytes), 0);
  const rows = [
    ["Urban 高さモデル (world-height)", formatBytes(sum(height, false)), formatBytes(sum(height, true))],
    ["Urban プレーン World (plain-world)", formatBytes(sum(plain, false)), formatBytes(sum(plain, true))],
  ];
  $("#cache-table tbody").replaceChildren(...rows.map((cells) => el("tr", {}, ...cells.map((cell) => el("td", {}, cell)))));
  $("#cache-prune").disabled = cache.prune_job?.state === "running" || urban.reclaimable_bytes === 0;
  const details = $("#cache-details");
  details.hidden = height.length === 0;
  $("#cache-entry-table tbody").replaceChildren(...height.map((entry) => el("tr", {},
    el("td", {}, entry.remove ? "削除" : "保持"),
    el("td", {}, formatBytes(entry.size_bytes)),
    el("td", {}, entry.reason),
    el("td", {}, el("code", {}, entry.mjcf || entry.path.split(/[\\/]/).pop())))));
  setStatus($("#cache-status"), "");
}

async function waitForJob(id) {
  for (;;) {
    const job = await api("GET", `jobs/${id}`);
    if (job.state !== "running") return job;
    await new Promise((resolve) => setTimeout(resolve, 700));
  }
}

async function loadCache() {
  try {
    state.cache = await api("GET", "cache");
    renderCache();
  } catch (error) {
    setStatus($("#cache-status"), error.message, "error");
  }
}

async function pruneCache() {
  const urban = state.cache?.urban;
  if (!urban) return;
  const count = [...urban.world_height, ...urban.plain_world].filter((entry) => entry.remove).length;
  if (!window.confirm(`Urban キャッシュ ${count} 件（${formatBytes(urban.reclaimable_bytes)}）を削除しますか？\n登録済み City の World は削除しません。`)) return;
  $("#cache-prune").disabled = true;
  try {
    const job = await api("POST", "cache/prune");
    const finished = await waitForJob(job.id);
    await loadCache();
    if (finished.state === "succeeded") setStatus($("#cache-status"), `Urban キャッシュを整理しました（${formatBytes(urban.reclaimable_bytes)}）`, "ok");
    else setStatus($("#cache-status"), `Urban キャッシュの整理に失敗しました（終了コード ${finished.exit_code}）: ${finished.lines.slice(-3).join(" ")}`, "error");
  } catch (error) {
    setStatus($("#cache-status"), error.message, "error");
    renderCache();
  }
}

// --- Composition list and editor -------------------------------------------------------

function renderCompositionList() {
  const list = $("#composition-list");
  list.replaceChildren(...state.compositions.map((item) => el("li", {},
    el("button", {
      "aria-current": String(state.current?.id === item.id),
      onclick: () => { if (confirmDiscard()) openComposition(item.id); },
      // A saved Composition naming what the workspace lacks (a City deleted, a repository missing).
      title: item.available === false ? `このワークスペースにないもの: ${item.missing.join("、")}` : "",
    }, item.id, el("span", { class: "meta" },
      `${item.vehicles} 台${item.editable ? "" : "・例"}${item.available === false ? "・使えないものあり" : ""}`)))));
  const runSelect = $("#run-composition");
  const selected = runSelect.value;
  runSelect.replaceChildren(...state.compositions.map((item) => el("option", { value: item.id }, compositionLabel(item))));
  selectRunComposition(selected);
}

async function loadCompositions() {
  state.compositions = await api("GET", "compositions");
  renderCompositionList();
}

async function openComposition(id) {
  state.current = await api("GET", `compositions/${id}`);
  // A fleet-only Composition may have no vehicles list.
  state.current.composition.vehicles = state.current.composition.vehicles || [];
  state.savedSnapshot = snapshot(state.current);
  state.selected = 0;
  renderEditor();
  renderCompositionList();
  rememberComposition(id);
  selectRunComposition(id);
  setStatus($("#compose-status"), state.current.editable ? "" : "例の Composition です。保存するとコピーが作られます。");
  loadWorld();
}

// Opening another Composition drops unsaved edits of the current one.
function confirmDiscard() {
  return !isDirty() || window.confirm(`Compose の「${state.current.id || "新しい Composition"}」には未保存の変更があります。破棄して開きますか？`);
}

// --- Placement ------------------------------------------------------------------------

function vehicleKind(asset) {
  if (!asset) return "other";
  return asset.id.includes("fpv") ? "fpv" : asset.category;
}

// --- Route Cars in the placement views ------------------------------------------------
// An api Car on a route starts at the route start set back by its offset,
// facing along the route (tools/urban_composition.py _assign_route_cars and
// _route_start_spawn). The placement views show that pose, not the placed spawn.

const ROUTE_SPACING_M = 6.0; // urban_composition.ADDED_CAR_SPACING_M

// Only Cars drive a route; people riding one (their api control) keep their placement.
function routeReferenceOf(vehicle) {
  return vehicle.control === "api" && assetById(vehicle.asset)?.category === "car" ? vehicle.params?.scenario : undefined;
}

// The same geometry as route_geometry.RouteGeometry.sample / heading_rad.
function routeSample(points, distance) {
  const segments = points.map((point, index) => {
    const next = points[(index + 1) % points.length];
    return { start: point, end: next, length: Math.hypot(next.east_m - point.east_m, next.north_m - point.north_m) };
  });
  const total = segments.reduce((sum, segment) => sum + segment.length, 0);
  if (!(total > 0)) return null;
  let remaining = ((distance % total) + total) % total;
  for (const segment of segments) {
    if (remaining <= segment.length || segment === segments.at(-1)) {
      const ratio = segment.length > 0 ? remaining / segment.length : 0;
      return {
        east: segment.start.east_m + ratio * (segment.end.east_m - segment.start.east_m),
        north: segment.start.north_m + ratio * (segment.end.north_m - segment.start.north_m),
        yaw: Math.atan2(segment.end.north_m - segment.start.north_m, segment.end.east_m - segment.start.east_m) * 180 / Math.PI,
      };
    }
    remaining -= segment.length;
  }
  return null;
}

// Offsets as the builder assigns them: route offsets for named Cars, unnamed
// Cars 6 m behind, the leading Car at 0.
function routeOffsets(scenario, names) {
  const listed = new Map((scenario.vehicles || []).map((item) => [item.name, Number(item.route_offset_m || 0)]));
  const offsets = new Map();
  for (const name of names) if (listed.has(name)) offsets.set(name, listed.get(name));
  for (const name of names) {
    if (offsets.has(name)) continue;
    offsets.set(name, offsets.size ? Math.min(...offsets.values()) - ROUTE_SPACING_M : 0);
  }
  const lead = Math.max(...offsets.values());
  return new Map([...offsets].map(([name, offset]) => [name, offset - lead]));
}

async function loadRouteStarts() {
  const vehicles = state.current?.composition.vehicles || [];
  state.routeData = state.routeData || {};
  const references = [...new Set(vehicles.map(routeReferenceOf).filter(Boolean))];
  await Promise.all(references.map(async (reference) => {
    if (reference in state.routeData) return;
    const item = scenarioFor(reference);
    try {
      state.routeData[reference] = item ? (await api("GET", `scenarios/${item.id}`)).scenario : null;
    } catch {
      state.routeData[reference] = null;
    }
  }));
  for (const vehicle of vehicles) vehicle._routeStart = undefined;
  for (const reference of references) {
    const scenario = state.routeData[reference];
    const points = scenario?.route?.points || [];
    if (points.length < 3) continue;
    const riders = vehicles.filter((vehicle) => routeReferenceOf(vehicle) === reference);
    const offsets = routeOffsets(scenario, riders.map((vehicle) => vehicle.name));
    for (const vehicle of riders) vehicle._routeStart = routeSample(points, offsets.get(vehicle.name));
  }
}

function composedRoutes() {
  const vehicles = state.current?.composition.vehicles || [];
  return [...new Set(vehicles.map(routeReferenceOf).filter(Boolean))]
    .map((reference) => state.routeData?.[reference]?.route?.points || [])
    .filter((points) => points.length >= 3);
}

// After a route or control change: move route Cars to their route starts.
async function refreshRouteStarts() {
  await loadRouteStarts();
  refreshPlacement();
  await Promise.all((state.current?.composition.vehicles || []).map(fetchHeight));
  renderEditor();
}

function routeLocked(vehicle) {
  if (!vehicle?._routeStart) return false;
  setStatus($("#compose-status"), `${vehicle.name} はルートの開始点から出発します。位置を変えるには Route タブでルートを編集してください。`);
  return true;
}

function placementVehicles() {
  return (state.current?.composition.vehicles || []).map((vehicle) => {
    const asset = assetById(vehicle.asset);
    const clearance = Number(asset?.ground_clearance_m ?? 0);
    const start = vehicle._routeStart;
    return {
      name: vehicle.name, kind: vehicleKind(asset), clearance,
      east: start ? start.east : Number(vehicle.spawn?.east_m ?? 0),
      north: start ? start.north : Number(vehicle.spawn?.north_m ?? 0),
      yaw: start ? start.yaw : Number(vehicle.spawn?.yaw_deg ?? 0),
      up: Number(vehicle._ground ?? 0) + clearance,
    };
  });
}

function refreshPlacement() {
  const vehicles = placementVehicles();
  state.placement?.setVehicles(vehicles, state.selected);
  state.map?.setVehicles(vehicles, state.selected);
  const fleetPoints = (state.current?.composition.fleets || []).flatMap(fleetGrid);
  state.placement?.setFleets(fleetPoints);
  state.map?.setFleets(fleetPoints);
  state.map?.setRoutes(composedRoutes());
  const selected = state.current?.composition.vehicles[state.selected];
  const start = selected?._routeStart;
  $("#placement-selected").textContent = !selected ? ""
    : start
      ? `選択中: ${selected.name}（ルートの開始点から出発: east ${round2(start.east)} m, north ${round2(start.north)} m, yaw ${Math.round(start.yaw)}°）`
      : `選択中: ${selected.name}（east ${selected.spawn.east_m} m, north ${selected.spawn.north_m} m, yaw ${selected.spawn.yaw_deg}°）`;
}

async function fetchHeight(vehicle) {
  const world = state.current?.composition.world;
  if (!world || !vehicle.spawn) return;
  const east = vehicle._routeStart ? vehicle._routeStart.east : vehicle.spawn.east_m;
  const north = vehicle._routeStart ? vehicle._routeStart.north : vehicle.spawn.north_m;
  try {
    const { ground_m: ground, rooftops } = await api("GET", `worlds/${world}/height?east=${east}&north=${north}`);
    vehicle._ground = ground;
    vehicle._rooftops = rooftops;
    vehicle._heightError = false;
  } catch {
    vehicle._ground = undefined;
    vehicle._heightError = true;
  }
}

async function loadWorld() {
  const worldId = state.current?.composition.world;
  if (!worldId) return;
  try {
    state.world = await api("GET", `worlds/${worldId}`);
  } catch (error) {
    state.world = null;
    state.placement?.clearWorld();
    $('#placement-views [data-view="map"]').disabled = true;
    if (state.view === "map") showPlacementView("three");
    const missing = !assetById(worldId);
    setStatus($("#compose-status"), missing
      ? `World「${worldId}」は登録されていません。World を選び直すか、City タブで作成・登録してください。`
      : `World を読み込めません: ${error.message}`, "error");
    for (const vehicle of state.current.composition.vehicles) {
      vehicle._ground = undefined;
      vehicle._heightError = true;
    }
    renderEditor();
    return;
  }
  if ($("#compose-status").classList.contains("error")) setStatus($("#compose-status"), "");
  const mapButton = $('#placement-views [data-view="map"]');
  mapButton.disabled = !state.world.map;
  if (!state.world.map && state.view === "map") showPlacementView("three");
  state.placement?.setWorld(state.world).catch((error) =>
    setStatus($("#compose-status"), `World の表示に失敗しました: ${error.message}`, "error"));
  if (state.world.map) {
    state.map?.setWorld(state.world);
    state.footprints = state.footprints || {};
    if (!(worldId in state.footprints)) {
      try { state.footprints[worldId] = (await api("GET", `worlds/${worldId}/footprints`)).buildings; }
      catch { state.footprints[worldId] = []; }
    }
    state.map?.setFootprints(state.footprints[worldId]);
  }
  await loadRouteStarts();
  refreshPlacement();
  await Promise.all(state.current.composition.vehicles.map(fetchHeight));
  renderEditor();
}

function showPlacementView(view) {
  state.view = view;
  for (const button of document.querySelectorAll("#placement-views button")) {
    button.setAttribute("aria-selected", String(button.dataset.view === view));
  }
  $("#placement-three").hidden = view !== "three";
  $("#placement-map").hidden = view !== "map";
  if (view === "map") {
    if (state.world?.map) state.map?.setWorld(state.world);
    state.map?.show();
    refreshPlacement();
  }
}

function selectVehicle(index) {
  if (index === state.selected) return;
  state.selected = index;
  renderEditor();
}

async function moveVehicle(index, east, north) {
  const vehicle = state.current?.composition.vehicles[index];
  if (!vehicle) return;
  state.selected = index;
  if (routeLocked(vehicle)) { renderEditor(); return; }
  vehicle.spawn = { ...vehicle.spawn, east_m: round2(east), north_m: round2(north) };
  vehicle._ground = undefined;
  vehicle._heightError = false;
  renderEditor();
  await fetchHeight(vehicle);
  renderEditor();
}

function setYaw(index, degrees) {
  const vehicle = state.current?.composition.vehicles[index];
  if (!vehicle || routeLocked(vehicle)) { renderEditor(); return; }
  vehicle.spawn.yaw_deg = ((Math.round(degrees) + 540) % 360) - 180;
  renderEditor();
}

function turnSelected(degrees) {
  const vehicle = state.current?.composition.vehicles[state.selected];
  if (!vehicle || routeLocked(vehicle)) return;
  vehicle.spawn.yaw_deg = ((Number(vehicle.spawn.yaw_deg) + degrees + 540) % 360) - 180;
  renderEditor();
}

async function initPlacement() {
  try {
    const { PlacementView } = await import("./placement.js");
    state.placement = new PlacementView($("#placement-three"), { onSelect: selectVehicle, onMove: moveVehicle, onTurn: setYaw });
  } catch (error) {
    $("#placement-three").replaceChildren(el("p", { class: "hint", style: "padding: 12px" },
      `3D 表示を読み込めませんでした（three.js の取得にネットワークが必要です）: ${error.message}`));
  }
  const { MapView } = await import("./map.js");
  state.map = new MapView($("#placement-map"), {
    onSelect: selectVehicle,
    onPick: pickOnMap,
    onMove: moveVehicle,
  });
  if (!window.L) $('#placement-views [data-view="map"]').disabled = true;
}

// A map click moves the selected vehicle; with a fleet only, the fleet centre.
function pickOnMap(east, north) {
  const composition = state.current?.composition;
  if (!composition) return;
  const fleets = composition.fleets || [];
  if (!composition.vehicles.length && fleets.length) {
    fleets[0].area = { east_m: round2(east), north_m: round2(north) };
    renderEditor();
    return;
  }
  moveVehicle(state.selected, east, north);
}

function newComposition() {
  const world = usableWorlds().find((item) => item.kind === "plain") || usableWorlds()[0];
  state.current = {
    id: "", editable: true,
    composition: { schema: "hakoniwa.composition/v1", id: "", world: world?.id, vehicles: [] },
  };
  state.savedSnapshot = null; // never saved
  state.selected = 0;
  renderEditor();
  renderCompositionList();
  setStatus($("#compose-status"), "");
  $("#composition-id").focus();
  loadWorld();
}

function defaultControl(asset) {
  return Object.keys(asset.controls)[0];
}

function addFleet(asset) {
  const composition = state.current.composition;
  composition.fleets = composition.fleets || [];
  let index = 1;
  const name = () => (index === 1 ? "Fleet" : `Fleet-${index}`);
  while (composition.fleets.some((fleet) => fleet.name === name())) index += 1;
  composition.fleets.push({
    name: name(), asset: asset.id, control: defaultControl(asset),
    count: Math.min(FLEET_DEFAULT_COUNT, asset.fleet.max_count),
    spacing_m: asset.fleet.default_spacing_m,
    area: { east_m: 0, north_m: 0 },
  });
  renderEditor();
}

function addVehicle() {
  const asset = assetById($("#add-asset").value);
  if (!asset || !state.current) return;
  if (asset.fleet) return addFleet(asset);
  const list = state.current.composition.vehicles;
  const prefix = { car: "Car", person: "Person" }[asset.category] ?? "Drone";
  let index = 1;
  while (list.some((vehicle) => vehicle.name === `${prefix}-${index}`)) index += 1;
  list.push({
    name: `${prefix}-${index}`, asset: asset.id, control: defaultControl(asset),
    spawn: { east_m: 0, north_m: 0, yaw_deg: 0 },
  });
  state.selected = list.length - 1;
  renderEditor();
  fetchHeight(list[state.selected]).then(renderEditor);
}

// --- Fleets (asset-contract 5.8) ----------------------------------------------------

// urban_composition.py FLEET_SPACING_RANGE_M.
const FLEET_SPACING_RANGE_M = [0.75, 5.0];
const FLEET_DEFAULT_COUNT = 10;
// drone_fleet_city.py SPAWN_CLEARANCE_RADIUS_M: the tightest grid pitch.
const FLEET_MIN_PITCH_M = 0.75;

// The spawn grid tools/drone_fleet_city.py lays out around the fleet area
// (_grid_spawn_offsets): columns run north, rows run west. The builder may
// shift the whole grid a little when its first choice is unsafe.
function fleetGrid(fleet) {
  const count = Math.max(0, Math.floor(Number(fleet.count) || 0));
  if (!count) return [];
  const spacing = Math.max(Number(fleet.spacing_m) || 0, FLEET_MIN_PITCH_M);
  const columns = Math.ceil(Math.sqrt(count));
  const rows = Math.ceil(count / columns);
  const width = (columns - 1) * spacing;
  const depth = (rows - 1) * spacing;
  const clearance = Number(assetById(fleet.asset)?.ground_clearance_m ?? 0);
  const points = [];
  for (let row = 0; row < rows && points.length < count; row += 1) {
    for (let column = 0; column < columns && points.length < count; column += 1) {
      const north = column * spacing - width / 2;
      const west = row * spacing - depth / 2;
      points.push({
        east: Number(fleet.area?.east_m ?? 0) - west,
        north: Number(fleet.area?.north_m ?? 0) + north,
        clearance,
      });
    }
  }
  return points;
}

function renderFleet(fleet, index) {
  const composition = state.current.composition;
  const asset = assetById(fleet.asset);
  const controls = asset ? Object.keys(asset.controls) : [fleet.control];
  const maxCount = asset?.fleet?.max_count ?? 1;
  const [minSpacing, maxSpacing] = FLEET_SPACING_RANGE_M;
  fleet.area = fleet.area || { east_m: 0, north_m: 0 };
  const field = (label, input) => el("label", { class: "field" }, label, input);
  const number = (value, attributes, onchange) => el("input", {
    type: "number", value: String(value), ...attributes,
    onchange: (event) => { onchange(Number(event.target.value)); renderEditor(); },
  });
  // tools/urban_composition.py to_fleet_recipe: one fleet and nothing else (for now).
  const conflict = composition.vehicles.length > 0 || (composition.fleets || []).length > 1;
  return el("div", { class: "vehicle fleet" },
    el("div", { class: "row" },
      field("名前", el("input", { value: fleet.name, onchange: (event) => { fleet.name = event.target.value.trim(); } })),
      el("label", { class: "field grow" }, "Asset", el("span", {}, asset ? `${asset.title} (${asset.id})` : fleet.asset)),
      field("制御", el("select", { onchange: (event) => { fleet.control = event.target.value; } },
        ...controls.map((name) => el("option", { value: name, selected: name === fleet.control },
          name === "rc" ? "RC（コントローラ）" : name === "schedule" ? "スケジュール" : "API（プログラム）")))),
      field(`台数 (1–${maxCount})`, number(fleet.count, { min: 1, max: maxCount, step: 1 },
        (value) => { fleet.count = Math.max(1, Math.min(maxCount, Math.round(value) || 1)); })),
      field(`間隔 (m, ${minSpacing}–${maxSpacing})`, number(fleet.spacing_m, { min: minSpacing, max: maxSpacing, step: 0.25 },
        (value) => { fleet.spacing_m = Math.max(minSpacing, Math.min(maxSpacing, value || minSpacing)); })),
      field("中心 east (m)", number(fleet.area.east_m, { step: 0.5 }, (value) => { fleet.area.east_m = value || 0; })),
      field("中心 north (m)", number(fleet.area.north_m, { step: 0.5 }, (value) => { fleet.area.north_m = value || 0; })),
      field("プロセス", el("input", {
        value: fleet.processes ?? "", placeholder: "自動",
        onchange: (event) => {
          const raw = event.target.value.trim();
          if (raw === "" || raw === "auto") delete fleet.processes;
          else fleet.processes = Math.round(Number(raw));
          renderEditor();
        },
      })),
      el("button", {
        class: "icon", title: "削除", "aria-label": `${fleet.name} を削除`,
        onclick: () => {
          composition.fleets.splice(index, 1);
          if (!composition.fleets.length) delete composition.fleets;
          renderEditor();
        },
      }, "✕")),
    el("p", { class: "hint" }, `${fleet.count} 機を ${fleet.spacing_m} m 間隔のグリッドで中心の周りに並べます（地図と 3D の点）。`
      + "高さは屋上も含めて起動時に計算します。" + (conflict ? "" : "地図をクリックすると中心を移動できます。")),
    conflict ? el("p", { class: "hint warn" }, "フリートは 1 つだけで、ほかの車両とは同じ Composition に入れられません（今の実行経路の制約）。") : null);
}

function numberInput(label, value, onchange, step = "0.1") {
  return el("label", { class: "field" }, label,
    el("input", { type: "number", step, value: String(value ?? 0), onchange: (event) => onchange(Number(event.target.value)) }));
}

function spawnInput(vehicle, label, key, step) {
  return numberInput(label, vehicle.spawn?.[key], async (value) => {
    vehicle.spawn[key] = value;
    if (key !== "yaw_deg") {
      vehicle._ground = undefined;
      vehicle._heightError = false;
      await fetchHeight(vehicle);
    }
    renderEditor();
  }, step);
}

// A Car's tire grip: multiplies the road friction its route sets (blank: 1.0).
function tireGripInput(vehicle) {
  return el("label", { class: "field", title: "ルートの路面摩擦に掛ける倍率。標準 1.0、高性能タイヤ 1.2 前後、すり減ったタイヤ 0.8 前後" },
    "タイヤグリップ",
    el("input", {
      type: "number", step: "0.05", min: "0.05", placeholder: "1.0",
      value: vehicle.tire_grip === undefined ? "" : String(vehicle.tire_grip),
      onchange: (event) => {
        const raw = event.target.value.trim();
        const value = Number(raw);
        if (raw === "" || !Number.isFinite(value) || value <= 0) delete vehicle.tire_grip;
        else vehicle.tire_grip = value;
      },
    }));
}

function renderVehicle(vehicle, index) {
  const composition = state.current.composition;
  const asset = assetById(vehicle.asset);
  const controls = asset ? Object.keys(asset.controls) : [vehicle.control];
  const params = asset?.controls[vehicle.control]?.params || {};
  vehicle.params = vehicle.params || {};

  const controlSelect = el("select", {
    onchange: (event) => { vehicle.control = event.target.value; vehicle.params = {}; renderEditor(); refreshRouteStarts(); },
  }, ...controls.map((name) => el("option", { value: name, selected: name === vehicle.control }, name === "rc" ? "RC（コントローラ）" : name === "schedule" ? "スケジュール" : "API（プログラム）")));

  const paramFields = Object.entries(params).map(([name, definition]) => definition.type === "path"
    && (definition.kinds || []).includes("drone-schedule") ? flightParamField(vehicle, name, definition)
    : definition.type === "path"
    && (definition.kinds || []).includes(ROUTE_KIND) ? routeParamField(vehicle, name, definition) : el("label", { class: "field" },
    `${name}${definition.required ? " *" : ""}`,
    el("input", {
      value: vehicle.params[name] ?? "",
      placeholder: definition.default !== undefined ? String(definition.default) : definition.type || "",
      onchange: (event) => {
        const raw = event.target.value.trim();
        if (raw === "") delete vehicle.params[name];
        else vehicle.params[name] = definition.type === "number" ? Number(raw) : raw;
      },
    })));

  const hasCars = composition.vehicles.some((item) => assetById(item.asset)?.category === "car");
  const mirrorable = asset?.category === "drone" && asset.interactions.includes("drone-mirror") && hasCars;
  composition.interactions = composition.interactions || [];
  const mirrored = composition.interactions.some((item) => item.type === "drone-mirror" && item.drone === vehicle.name);
  const mirror = mirrorable ? el("label", { class: "field" }, "Car 世界に反映",
    el("input", {
      type: "checkbox", checked: mirrored,
      onchange: (event) => {
        composition.interactions = composition.interactions.filter((item) => item.drone !== vehicle.name);
        if (event.target.checked) composition.interactions.push({ type: "drone-mirror", drone: vehicle.name });
      },
    })) : null;

  const clearance = Number(asset?.ground_clearance_m ?? 0);
  const height = el("span", { class: "height" }, vehicle._heightError ? "高さ: 不明"
    : vehicle._ground === undefined ? "高さ: 計算中…"
    : `地面 ${vehicle._ground.toFixed(2)} m + ${clearance} m = ${(vehicle._ground + clearance).toFixed(2)} m`
      + (vehicle._rooftops === false ? "（屋上は未考慮）" : ""));
  return el("div", {
    class: `vehicle${index === state.selected ? " selected" : ""}`,
    onclick: (event) => { if (!event.target.closest("input, select, button")) selectVehicle(index); },
  },
    el("div", { class: "row" },
      el("label", { class: "field" }, "名前", el("input", {
        value: vehicle.name,
        onchange: (event) => {
          const previous = vehicle.name;
          vehicle.name = event.target.value.trim();
          for (const item of composition.interactions || []) if (item.drone === previous) item.drone = vehicle.name;
        },
      })),
      el("label", { class: "field grow" }, "Asset", el("span", {}, asset ? `${asset.title} (${asset.id})` : vehicle.asset)),
      el("label", { class: "field" }, "制御", controlSelect),
      spawnInput(vehicle, "east (m)", "east_m", "0.1"),
      spawnInput(vehicle, "north (m)", "north_m", "0.1"),
      spawnInput(vehicle, "yaw (°)", "yaw_deg", "1"),
      asset?.category === "car" ? tireGripInput(vehicle) : null,
      height,
      mirror,
      el("button", {
        class: "icon", title: "削除", "aria-label": `${vehicle.name} を削除`,
        onclick: () => {
          composition.vehicles.splice(index, 1);
          composition.interactions = (composition.interactions || []).filter((item) => item.drone !== vehicle.name);
          state.selected = Math.max(0, Math.min(state.selected, composition.vehicles.length - 1));
          renderEditor();
        },
      }, "✕")),
    paramFields.length ? el("div", { class: "row params" }, ...paramFields) : null,
    vehicle.program ? el("p", { class: "hint" }, `プログラム差し替え: ${vehicle.program}`) : null);
}

function renderEditor() {
  const current = state.current;
  const editor = $(".editor");
  editor.hidden = !current;
  if (!current) return;
  const composition = current.composition;
  $("#composition-id").value = current.id;
  const worldSelect = $("#world-select");
  worldSelect.querySelector("option[data-missing]")?.remove();
  if (composition.world && !assetById(composition.world)) {
    worldSelect.prepend(el("option", { value: composition.world, "data-missing": true }, `（未登録）${composition.world}`));
  }
  worldSelect.value = composition.world;
  const fleets = composition.fleets || [];
  $("#vehicles").replaceChildren(...(composition.vehicles.length || fleets.length
    ? [...composition.vehicles.map(renderVehicle), ...fleets.map(renderFleet)]
    : [el("p", { class: "hint" }, "車両を追加してください")]));
  refreshPlacement();
}

function setStatus(node, message, kind = "") {
  node.textContent = message;
  node.className = `status ${kind}`;
}

async function saveComposition() {
  const current = state.current;
  if (!current) return;
  const id = current.id;
  const status = $("#compose-status");
  // tools/urban_studio.py COMPOSITION_ID: without one the request has no target.
  if (!/^[a-z0-9][a-z0-9-]{0,63}$/.test(id)) {
    setStatus(status, id
      ? `ID「${id}」は使えません（英小文字・数字・ハイフン、64 文字まで、先頭は英小文字か数字）`
      : "上の「ID」を入れてから保存してください（例: tocho-demo。英小文字・数字・ハイフン）", "error");
    $("#composition-id").focus();
    return;
  }
  const composition = savedForm(current.composition);
  setStatus(status, "検証中…");
  try {
    const plan = await api("PUT", `compositions/${id}`, composition);
    state.current = { id, editable: true, composition: { ...current.composition, id } };
    state.savedSnapshot = snapshot(state.current);
    rememberComposition(id);
    await loadCompositions();
    selectRunComposition(id);
    setStatus(status, `保存しました（経路: ${plan.route}${plan.managed_recipe ? "・managed Recipe あり" : ""}）`, "ok");
  } catch (error) {
    setStatus(status, error.message, "error");
  }
}

// --- Route (Car route scenarios) ------------------------------------------------------

const ROUTE_KIND = "car-route-scenario";
// Pure-pursuit controller values that work for the Golf Cart; the Route tab edits only speed.
// The route's road width when it sets none (apps/car/scenario_executor.py DEFAULT_ROAD_WIDTH_M).
const DEFAULT_ROAD_WIDTH_M = 6.0;

function routeRoadWidth(scenario) {
  return scenario?.route?.road_width_m ?? DEFAULT_ROAD_WIDTH_M;
}

// A number cell that may be blank (the key is then left out of the point).
function optionalCell(point, key, step, placeholder, parse) {
  return el("td", {}, el("input", {
    type: "number", step, min: "0", placeholder,
    value: point[key] === undefined || point[key] === null ? "" : String(point[key]),
    onchange: (event) => {
      const raw = event.target.value.trim();
      if (raw === "") delete point[key];
      else point[key] = parse(raw);
      renderRoute();
    },
  }));
}

const DEFAULT_ROUTE_CONTROL = { speed_m_s: 1.0, lookahead_m: 2.5, position_gain: 0.8, wheelbase_m: 1.55, max_steering_deg: 32.0 };

function newRouteScenario(world) {
  return {
    schema_version: 2, name: "", rate_hz: 50, start_delay_sec: 1.0, loop_count: "forever",
    meta: { world },
    vehicles: [{ name: "Car-1", route_offset_m: 0.0 }],
    control: { ...DEFAULT_ROUTE_CONTROL },
    route: { closed: true, points: [] },
  };
}

async function loadScenarios() {
  state.scenarios = await api("GET", "scenarios");
  renderRouteList();
}

function renderRouteList() {
  $("#route-list").replaceChildren(...state.scenarios.map((item) => el("li", {},
    el("button", {
      "aria-current": String(state.route?.id === item.id),
      onclick: () => openRoute(item.id),
    }, item.name, el("span", { class: "meta" }, `${item.id}・${item.points} 点${item.editable ? "" : "・例"}`)))));
}

async function openRoute(id) {
  const loaded = await api("GET", `scenarios/${id}`);
  const scenario = loaded.scenario;
  scenario.meta = scenario.meta || {};
  scenario.route.points = scenario.route.points || [];
  // savedId: the saved (not example) file this route came from, the one 削除 removes.
  state.route = {
    id, editable: loaded.editable, savedId: loaded.editable ? id : null,
    scenario, conflicts: loaded.conflicts || [], checked: true,
    clearance: { clearance_m: loaded.clearance_m, vehicle: loaded.vehicle },
  };
  state.routePoint = -1;
  setStatus($("#route-list-status"), "");
  renderRouteList();
  renderRoute();
  setStatus($("#route-status"), loaded.editable ? ""
    : "例のルートです。保存するとコピーが作られます。" + (scenario.meta.world ? "" : " World が未設定なので、使う World を選んでください。"));
  await loadRouteWorld();
}

function newRoute() {
  const world = state.current?.composition.world
    || (usableWorlds().find((item) => item.kind === "city") || usableWorlds()[0])?.id;
  // No points yet, so nothing to check.
  state.route = { id: "", editable: true, scenario: newRouteScenario(world), conflicts: [], checked: true };
  state.routePoint = -1;
  setStatus($("#route-list-status"), "");
  renderRouteList();
  renderRoute();
  setStatus($("#route-status"), "");
  $("#route-id").focus();
  loadRouteWorld();
}

async function loadRouteWorld() {
  const worldId = state.route?.scenario.meta.world;
  const mapNode = $("#route-map");
  let hasMap = false;
  if (worldId && state.routeMap) {
    try {
      const info = await api("GET", `worlds/${worldId}`);
      hasMap = state.routeMap.setWorld(info);
      await state.routeView?.setWorld(info);
    } catch (error) {
      setStatus($("#route-status"), error.message, "error");
    }
  }
  mapNode.hidden = !hasMap;
  if (state.route) refreshRouteLine(state.route);
  $("#route-map-hint").textContent = hasMap
    ? "地図をクリックすると点を追加します。点はドラッグで移動、クリックで選択します。点は番号順に結ばれ、最後の点から最初の点へ戻るループになります（3点以上）。"
    : "この World には地図がありません。「点を追加」で点を増やし、east / north を数値で入力してください（World の中心からのメートル）。";
  if (hasMap) {
    state.routeMap.show();
    await showRouteFootprints(worldId);
    state.routeMap.setRoute(state.route.scenario.route.points, state.routePoint, state.route.conflicts || []);
  }
}

// Building outlines are the collision walls a Car cannot drive through.
async function showRouteFootprints(worldId) {
  state.footprints = state.footprints || {};
  if (!(worldId in state.footprints)) {
    try {
      state.footprints[worldId] = (await api("GET", `worlds/${worldId}/footprints`)).buildings;
    } catch {
      state.footprints[worldId] = [];
    }
  }
  state.routeMap.setFootprints(state.footprints[worldId], $("#route-show-buildings").checked);
}

function routeNumber(value, fallback) {
  const number = Number(value);
  return Number.isFinite(number) ? number : fallback;
}

// A point edit makes the last building check stale until the next save.
const ROUTE_CHECK_DELAY_MS = 400;

// {clearance_m, vehicle} from the route check: which Car's width it used.
function clearanceText(clearance, which) {
  if (!clearance) return "";
  const vehicle = clearance.vehicle;
  return vehicle
    ? `当たりの判定: ${vehicle.title}（幅 ${vehicle.width_m} m、${which}）が壁から ${clearance.clearance_m} m 以上離れて通れるか。`
    : `当たりの判定: 壁から ${clearance.clearance_m} m 以上離れて通れるか（車の寸法が未登録のため既定値）。`;
}

// Points changed: check the route against the World's walls once editing pauses.
function routeEdited() {
  const route = state.route;
  if (!route) return;
  route.checked = false;
  clearTimeout(state.routeCheckTimer);
  state.routeCheckTimer = setTimeout(() => checkRouteNow(route), ROUTE_CHECK_DELAY_MS);
}

async function checkRouteNow(route) {
  const world = route.scenario.meta.world;
  const points = route.scenario.route.points;
  const version = (route.checkVersion = (route.checkVersion || 0) + 1);
  let conflicts = [];
  let clearance = route.clearance;
  if (world && points.length >= 3) {
    try {
      const checked = await api("POST", `worlds/${world}/route-check`, { points });
      conflicts = checked.conflicts;
      clearance = { clearance_m: checked.clearance_m, vehicle: checked.vehicle };
    } catch {
      return; // leave it unchecked; saving checks again
    }
  }
  // A newer edit (or another route) supersedes this answer.
  if (state.route !== route || route.checkVersion !== version) return;
  route.conflicts = conflicts;
  route.clearance = clearance;
  route.checked = true;
  renderRoute();
  refreshRouteLine(route);
}

// The route on the World for the 3D view: the loop at the height of the surface under it.
async function refreshRouteLine(route) {
  const world = route.scenario.meta.world;
  const points = route.scenario.route.points;
  const version = (route.lineVersion = (route.lineVersion || 0) + 1);
  let line = { points: [], corners: [] };
  if (world && points.length >= 2) {
    try {
      line = await api("POST", `worlds/${world}/route-line`, { points });
    } catch {
      return; // the map still edits the route
    }
  }
  if (state.route !== route || route.lineVersion !== version) return;
  route.line3d = line;
  renderRoute3d();
}

function renderRoute3d() {
  const route = state.route;
  if (!route || !state.routeView) return;
  state.routeView.setRoute(route.line3d?.points || [], route.line3d?.corners || [], state.routePoint, route.conflicts || [],
    route.scenario?.route?.points || [], routeRoadWidth(route.scenario));
}

function addRoutePoint(east, north) {
  routeEdited();
  const points = state.route.scenario.route.points;
  points.push({ name: `p${points.length + 1}`, east_m: round2(east), north_m: round2(north) });
  state.routePoint = points.length - 1;
  renderRoute();
}

function renderRoute() {
  const route = state.route;
  $(".route-editor").hidden = !route;
  if (!route) return;
  const scenario = route.scenario;
  $("#route-delete").hidden = !route.savedId;
  $("#route-id").value = route.id;
  $("#route-name").value = scenario.name || "";
  const worldSelect = $("#route-world");
  worldSelect.replaceChildren(
    el("option", { value: "" }, "（未設定）"),
    ...usableWorlds().map((world) => el("option", { value: world.id }, `${world.title}（${worldKindLabel(world.kind)}）`)));
  worldSelect.value = scenario.meta.world || "";
  $("#route-speed").value = scenario.control?.speed_m_s ?? DEFAULT_ROUTE_CONTROL.speed_m_s;
  const forever = scenario.loop_count === "forever";
  $("#route-forever").checked = forever;
  $("#route-loops").disabled = forever;
  $("#route-loops").value = forever ? "" : scenario.loop_count;
  $("#route-delay").value = scenario.start_delay_sec ?? 1.0;
  $("#route-road-width").value = scenario.route.road_width_m ?? "";
  $("#route-road-width").placeholder = String(DEFAULT_ROAD_WIDTH_M);

  $("#route-vehicles").replaceChildren(...scenario.vehicles.map((vehicle, index) => el("div", { class: "route-vehicle" },
    el("label", { class: "field" }, "名前", el("input", {
      value: vehicle.name, size: 8, onchange: (event) => { vehicle.name = event.target.value.trim(); },
    })),
    el("label", { class: "field" }, "間隔 (m)", el("input", {
      type: "number", step: "0.5", max: "0", value: String(vehicle.route_offset_m ?? 0), disabled: index === 0,
      onchange: (event) => { vehicle.route_offset_m = routeNumber(event.target.value, 0); },
    })),
    index > 0 ? el("button", {
      class: "icon", title: "削除", onclick: () => { scenario.vehicles.splice(index, 1); renderRoute(); },
    }, "✕") : null)));

  const points = scenario.route.points;
  $("#route-points tbody").replaceChildren(...(points.length ? points.map((point, index) => {
    const cell = (key, step) => el("td", {}, el("input", {
      type: "number", step, value: String(point[key] ?? 0),
      onchange: (event) => { point[key] = routeNumber(event.target.value, 0); routeEdited(); renderRoute(); },
    }));
    return el("tr", {
      class: index === state.routePoint ? "selected" : "",
      onclick: (event) => { if (!event.target.closest("input, button")) { state.routePoint = index; renderRoute(); } },
    },
      el("td", {}, String(index + 1)),
      el("td", {}, el("input", { value: point.name || "", onchange: (event) => { point.name = event.target.value.trim(); renderRoute(); } })),
      cell("east_m", "0.1"), cell("north_m", "0.1"), cell("dwell_sec", "0.5"),
      // Road friction on the leg to the next point (blank: the model's).
      optionalCell(point, "road_friction", "0.05", "—", (raw) => Math.max(0, routeNumber(raw, 1))),
      // That leg's road width (blank: the route's).
      optionalCell(point, "road_width_m", "0.5", String(routeRoadWidth(scenario)), (raw) => Math.max(0.5, routeNumber(raw, 6))),
      el("td", {}, el("button", {
        class: "icon", title: "削除", onclick: () => {
          points.splice(index, 1);
          routeEdited();
          state.routePoint = Math.min(state.routePoint, points.length - 1);
          renderRoute();
        },
      }, "✕")));
  }) : [el("tr", {}, el("td", { colspan: 8, class: "hint" }, "点がありません"))]));
  const conflictList = $("#route-conflicts");
  const conflicts = route.conflicts || [];
  conflictList.hidden = !conflicts.length && route.checked;
  conflictList.replaceChildren(...(conflicts.length
    ? conflicts.map((conflict) => el("li", {},
      `点${conflict.from}→点${conflict.to}：${conflict.reason === "inside" ? "建物の中に入ります" : "建物の壁に近すぎます（車の幅では通れません）"}`
      + `（${conflict.at[0]}E, ${conflict.at[1]}N）`))
    : route.checked ? [] : [el("li", { class: "hint" }, "建物との当たりをチェックしています…")]));
  $("#route-clearance").textContent = clearanceText(route.clearance, "登録済みの車で一番幅が広いもの");
  if (!$("#route-map").hidden) state.routeMap?.setRoute(points, state.routePoint, conflicts, routeRoadWidth(scenario));
  renderRoute3d();
}

async function saveRoute() {
  const route = state.route;
  if (!route) return;
  const status = $("#route-status");
  if (!route.id) { setStatus(status, "ID を入力してください", "error"); return; }
  const scenario = route.scenario;
  // Drop unset dwell values so the saved file stays minimal.
  scenario.route.points = scenario.route.points.map((point) => {
    const copy = { ...point };
    if (!copy.dwell_sec) delete copy.dwell_sec;
    return copy;
  });
  setStatus(status, "検証中…");
  try {
    const saved = await api("PUT", `scenarios/${route.id}`, scenario);
    route.editable = true;
    route.savedId = route.id;
    state.routeData = {}; // Compose re-reads the saved route for its route starts
    state.routeChecks = {};
    route.conflicts = saved.conflicts || [];
    route.clearance = { clearance_m: saved.clearance_m, vehicle: saved.vehicle };
    route.checked = true;
    await loadScenarios();
    renderEditor(); // Compose selectors list the new or renamed route
    renderRoute();
    if (route.conflicts.length) {
      setStatus(status, `保存しました。ただし ${route.conflicts.length} 区間が建物の壁にぶつかります（赤い破線）。点を動かして保存し直してください。`, "error");
    } else {
      setStatus(status, "保存しました。建物にぶつかる区間はありません。Compose の API の車で、このルートを選べます。", "ok");
    }
  } catch (error) {
    setStatus(status, error.message, "error");
  }
}

async function deleteRoute() {
  const route = state.route;
  if (!route?.savedId) return;
  if (!window.confirm(`ルート「${route.scenario.name || route.savedId}」（${route.savedId}）を削除しますか？\n元に戻せません。`)) return;
  const status = $("#route-status");
  try {
    await api("DELETE", `scenarios/${route.savedId}`);
    state.route = null;
    state.routeData = {};
    state.routeChecks = {};
    await loadScenarios();
    renderEditor(); // Compose selectors drop the route
    renderRoute();
    setStatus($("#route-list-status"), `ルート ${route.savedId} を削除しました。`, "ok");
  } catch (error) {
    setStatus(status, error.message, "error");
  }
}

async function initRoute() {
  const { RouteMapView, RouteView3D } = await import("./route.js");
  try {
    state.routeView = new RouteView3D($("#route-3d"), {
      onSelect: (index) => { state.routePoint = index; renderRoute(); },
    });
  } catch {
    state.routeView = null; // no WebGL: the map still edits the route
  }
  $("#route-focus-all").addEventListener("click", () => state.routeView?.focusRoute());
  $("#route-focus-point").addEventListener("click", () => {
    if (state.routePoint >= 0) state.routeView?.focusPoint(state.routePoint);
  });
  state.routeMap = new RouteMapView($("#route-map"), {
    onAdd: (east, north) => { if (state.route) addRoutePoint(east, north); },
    onSelect: (index) => { state.routePoint = index; renderRoute(); },
    onMove: (index, east, north) => {
      const point = state.route?.scenario.route.points[index];
      if (!point) return;
      routeEdited();
      point.east_m = round2(east);
      point.north_m = round2(north);
      state.routePoint = index;
      renderRoute();
    },
  });
  $("#new-route").addEventListener("click", newRoute);
  $("#route-show-buildings").addEventListener("change", () => {
    const worldId = state.route?.scenario.meta.world;
    if (worldId && !$("#route-map").hidden) showRouteFootprints(worldId);
  });
  $("#route-save").addEventListener("click", saveRoute);
  $("#route-delete").addEventListener("click", deleteRoute);
  $("#route-add-point").addEventListener("click", () => {
    if (!state.route) return;
    const last = state.route.scenario.route.points.at(-1);
    addRoutePoint((last?.east_m ?? 0) + 5, last?.north_m ?? 0);
  });
  $("#route-add-vehicle").addEventListener("click", () => {
    if (!state.route) return;
    const vehicles = state.route.scenario.vehicles;
    const offset = (vehicles.at(-1)?.route_offset_m ?? 0) - 6;
    vehicles.push({ name: `Car-${vehicles.length + 1}`, route_offset_m: offset });
    renderRoute();
  });
  const bind = (selector, apply) => $(selector).addEventListener("change", (event) => {
    if (state.route) { apply(state.route, event.target); renderRoute(); }
  });
  bind("#route-id", (route, input) => { route.id = input.value.trim(); });
  bind("#route-name", (route, input) => { route.scenario.name = input.value.trim(); });
  bind("#route-world", (route, input) => {
    route.scenario.meta.world = input.value || undefined;
    loadRouteWorld();
    routeEdited();
  });
  bind("#route-speed", (route, input) => {
    route.scenario.control = { ...DEFAULT_ROUTE_CONTROL, ...route.scenario.control, speed_m_s: routeNumber(input.value, 1.0) };
  });
  bind("#route-forever", (route, input) => { route.scenario.loop_count = input.checked ? "forever" : 1; });
  bind("#route-loops", (route, input) => { route.scenario.loop_count = Math.max(1, Math.round(routeNumber(input.value, 1))); });
  bind("#route-delay", (route, input) => { route.scenario.start_delay_sec = Math.max(0, routeNumber(input.value, 1.0)); });
  bind("#route-road-width", (route, input) => {
    if (input.value.trim() === "") delete route.scenario.route.road_width_m;
    else route.scenario.route.road_width_m = Math.max(0.5, routeNumber(input.value, DEFAULT_ROAD_WIDTH_M));
  });
}

// Compose -> Route: edit the route a Car uses.
// A Composition may name a route by its ${repo:...} reference or by its file path.
function scenarioFor(value) {
  return state.scenarios.find((scenario) => scenario.reference === value || scenario.path === value);
}

async function editRouteFor(reference) {
  const item = scenarioFor(reference);
  showTab("route");
  if (item) await openRoute(item.id);
  else newRoute();
}

// The scenario param of an API Car: pick a saved or example route.
function routeParamField(vehicle, name, definition) {
  const composition = state.current.composition;
  const value = vehicle.params[name] ?? "";
  const known = Boolean(value) && Boolean(scenarioFor(value));
  const ordered = [...state.scenarios].sort((a, b) =>
    Number(b.world === composition.world) - Number(a.world === composition.world) || a.name.localeCompare(b.name));
  const select = el("select", {
    onchange: (event) => {
      if (event.target.value) vehicle.params[name] = event.target.value;
      else delete vehicle.params[name];
      renderEditor();
      refreshRouteStarts();
    },
  },
    el("option", { value: "" }, "（ルートを選択）"),
    !known && value ? el("option", { value }, `（現在）${value}`) : null,
    ...ordered.map((item) => el("option", { value: item.reference },
      `${item.name}（${item.id}）${item.world && item.world !== composition.world ? "・別の World" : item.world ? "" : "・World 未設定"}`)));
  const chosen = scenarioFor(value);
  select.value = chosen ? chosen.reference : value;
  const warning = chosen && chosen.world && chosen.world !== composition.world
    ? el("span", { class: "hint error" }, "別の World 用のルートです（座標が合わない可能性があります）")
    : null;
  const check = value ? composedRouteCheck(value, composition) : null;
  const blocked = check?.conflicts.length
    ? el("span", { class: "hint error" }, `このルートは ${check.conflicts.length} 区間がこの World の建物の壁にぶつかります（車が止まります）。「ルートを編集」で直してください。`
      + (check.vehicle ? `判定は ${check.vehicle.title}（幅 ${check.vehicle.width_m} m）。` : ""))
    : null;
  // The route decides where a Car starts; its placed spawn is not used. People ride by its people: section.
  const note = !value ? null : routeReferenceOf(vehicle)
    ? el("span", { class: "hint" }, "初期位置はルートの開始点です（同じルートの2台目以降は、ルートで決めた間隔だけ後ろ）。配置の east / north / yaw は使いません。")
    : el("span", { class: "hint" }, "このルートの people: 節のとおりに乗り降りします。初期位置は配置の east / north / yaw です。");
  return el("label", { class: "field grow" }, `ルート${definition.required ? " *" : ""}`,
    el("div", { class: "row" }, select,
      el("button", { class: "secondary", onclick: (event) => { event.preventDefault(); editRouteFor(value); } }, "ルートを編集")),
    warning, blocked, note);
}

// A Composition's route checked on its World for the widest Car following it,
// once per (route, World, Cars) and cached; null until known.
function composedRouteCheck(reference, composition) {
  const world = composition.world;
  const points = state.routeData?.[reference]?.route?.points;
  if (!world || !points || points.length < 3) return null;
  const assets = [...new Set(composition.vehicles
    .filter((vehicle) => routeReferenceOf(vehicle) === reference).map((vehicle) => vehicle.asset))].sort();
  state.routeChecks = state.routeChecks || {};
  const key = `${reference}|${world}|${assets.join(",")}`;
  if (!(key in state.routeChecks)) {
    state.routeChecks[key] = null;
    api("POST", `worlds/${world}/route-check`, { points, assets })
      .then((checked) => { state.routeChecks[key] = checked; renderEditor(); })
      .catch(() => { delete state.routeChecks[key]; });
  }
  return state.routeChecks[key];
}

// --- Simulation ---------------------------------------------------------------------

// Warn when Compose holds edits that Simulation (which runs the saved file) will not use.
function renderUnsavedNotice() {
  const notice = $("#run-unsaved");
  const current = state.current;
  const runId = $("#run-composition").value;
  const relevant = current && (!current.id || current.id === runId || !state.savedSnapshot);
  notice.hidden = !(isDirty() && relevant);
  if (notice.hidden) return;
  $("#run-unsaved-text").textContent = current.id && state.savedSnapshot
    ? `Compose の「${current.id}」に未保存の変更があります。Simulation が実行するのは保存済みの内容です。`
    : "Compose の新しい Composition はまだ保存されていません。保存すると、ここで選んで実行できます。";
}

function formatTime(epochSeconds) {
  return epochSeconds ? new Date(epochSeconds * 1000).toLocaleString() : "";
}

function renderRunSummary(item, plan) {
  const vehicles = (item.vehicle_list || []).map((vehicle) =>
    el("li", {}, el("strong", {}, vehicle.name), ` ${vehicle.title}（${vehicle.control}）`));
  const fleets = (item.fleets || []).map((fleet) =>
    el("li", {}, el("strong", {}, fleet.name), ` ${fleet.title}×${fleet.count}（${fleet.control}・フリート）`));
  return [
    el("div", { class: "summary-line" },
      el("span", { class: "summary-label" }, "World"),
      `${item.world_title}（${worldKindLabel(item.world_kind)}）`),
    el("div", { class: "summary-line" },
      el("span", { class: "summary-label" }, "車両"),
      el("ul", { class: "summary-vehicles" }, ...vehicles, ...fleets)),
    el("div", { class: "summary-line hint" },
      plan ? `経路: ${plan.route}${plan.managed_recipe ? "・managed Recipe あり" : ""} ／ ` : "",
      item.editable ? `保存: ${formatTime(item.updated_at)}` : "例（読み取り専用）"),
  ];
}

async function refreshRunPlan() {
  const id = $("#run-composition").value;
  const node = $("#run-plan");
  $("#run-open-compose").disabled = !id;
  if (!id) { node.replaceChildren(); return; }
  const item = state.compositions.find((composition) => composition.id === id);
  try {
    const plan = await api("GET", `compositions/${id}/plan`);
    node.replaceChildren(...renderRunSummary(item || { id }, plan));
    node.classList.remove("error");
  } catch (error) {
    node.replaceChildren(...(item ? renderRunSummary(item, null) : []), el("div", {}, error.message));
    node.classList.add("error");
  }
  refreshViewer();
}

// Simulation -> Compose: look at (or edit) the selected Composition.
async function openRunCompositionInCompose() {
  const id = $("#run-composition").value;
  if (!id) return;
  if (state.current?.id !== id) {
    if (!confirmDiscard()) return;
    await openComposition(id);
  }
  showTab("compose");
}

// The Viewer links (each opens the Viewer in its own browser tab): shown once
// the Composition is configured, usable only while the simulation runs (its
// Viewer server listens), so a click never meets a closed server.
async function refreshViewer() {
  const id = $("#run-composition").value;
  const links = [[$("#viewer-link"), "url"], [$("#viewer-collider-link"), "collider_url"]];
  let answer = {};
  try {
    if (id) answer = await api("GET", `compositions/${id}/viewer`);
  } catch {
    answer = {};
  }
  for (const [link, key] of links) {
    link.hidden = !answer[key];
    if (answer[key]) link.href = forThisPage(answer[key]);
    link.classList.toggle("unavailable", !answer.running);
    link.setAttribute("aria-disabled", String(!answer.running));
    link.tabIndex = answer.running ? 0 : -1;
  }
  $("#viewer-hint").hidden = !answer.url || Boolean(answer.running);
  viewerLanUrl = answer.lan_url ?? null;
  $("#viewer-lan-button").hidden = !(viewerLanUrl && answer.running);
  if (!viewerLanUrl || !answer.running) $("#viewer-lan").hidden = true;
  else if (!$("#viewer-lan").hidden) await showViewerLan();
}

// "スマホ・別の PC で見る": the Viewer URL for another device on the local
// network, with a QR code to open it on a phone.
let viewerLanUrl = null;
const QR_SCRIPT = "https://cdnjs.cloudflare.com/ajax/libs/qrcode-generator/1.4.4/qrcode.min.js";
let qrLoading = null;

function loadQr() {
  if (globalThis.qrcode) return Promise.resolve(globalThis.qrcode);
  qrLoading ??= new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = QR_SCRIPT;
    script.crossOrigin = "anonymous";
    script.onload = () => resolve(globalThis.qrcode);
    script.onerror = () => { qrLoading = null; reject(new Error("QR library not loaded")); };
    document.head.append(script);
  });
  return qrLoading;
}

async function showViewerLan() {
  if (!viewerLanUrl) return;
  const link = $("#viewer-lan-url");
  link.href = viewerLanUrl;
  link.textContent = viewerLanUrl;
  const box = $("#viewer-lan-qr");
  try {
    const qrcode = await loadQr();
    const qr = qrcode(0, "M");
    qr.addData(viewerLanUrl);
    qr.make();
    box.innerHTML = qr.createSvgTag({ cellSize: 4, margin: 0, scalable: true });
  } catch {
    box.textContent = "QR コードを表示できません（インターネット接続を確認してください）";
  }
  $("#viewer-lan").hidden = false;
}

$("#viewer-lan-button").addEventListener("click", async () => {
  if ($("#viewer-lan").hidden) await showViewerLan();
  else $("#viewer-lan").hidden = true;
});

function renderProgress(job) {
  const bar = $("#progress-bar");
  const text = $("#progress-text");
  const progress = job.progress;
  if (job.state !== "running") {
    bar.classList.remove("indeterminate");
    bar.style.width = job.state === "succeeded" ? "100%" : bar.style.width;
    setStatus(text, `${job.command}: ${job.state === "succeeded" ? "完了" : `失敗 (exit ${job.exit_code})`}`,
      job.state === "succeeded" ? "ok" : "error");
    return;
  }
  if (progress?.percent !== undefined) {
    bar.classList.remove("indeterminate");
    bar.style.width = `${progress.percent}%`;
  } else {
    bar.classList.add("indeterminate");
  }
  const detail = progress ? [progress.phase, progress.model,
    progress.total ? `${progress.current}/${progress.total}` : null,
    progress.elapsed_sec !== undefined ? `${progress.elapsed_sec}s` : null].filter(Boolean).join(" ") : "";
  setStatus(text, `${job.command} 実行中… ${detail}`);
}

async function pollJob() {
  const job = state.job;
  if (!job) return;
  try {
    const snapshot = await api("GET", `jobs/${job.id}?since=${job.lineCount}`);
    job.lineCount = snapshot.line_count;
    const log = $("#log");
    if (snapshot.lines.length) {
      const atBottom = log.scrollTop + log.clientHeight >= log.scrollHeight - 20;
      log.textContent += snapshot.lines.join("\n") + "\n";
      if (atBottom) log.scrollTop = log.scrollHeight;
    }
    renderProgress(snapshot);
    if (snapshot.state === "running") {
      state.pollTimer = setTimeout(pollJob, 700);
      return;
    }
    setRunning(false);
    if (snapshot.state === "succeeded" && ["configure", "start", "stop"].includes(snapshot.command)) refreshViewer();
  } catch (error) {
    setStatus($("#progress-text"), error.message, "error");
    setRunning(false);
  }
}

function setRunning(running) {
  for (const button of document.querySelectorAll("[data-command]")) button.disabled = running;
}

// Real-time factor from the running simulation's pacer (GET .../rtf).
const RTF_SLOW = 0.95;       // below this the simulation cannot keep up
const RTF_STALE_SEC = 15;    // no report for this long: not running (the pacer reports every 2 s)

async function pollRtf() {
  clearTimeout(state.rtfTimer);
  const id = $("#run-composition").value;
  const node = $("#rtf");
  if (id && !$("#tab-simulation").hidden) {
    try {
      const { report } = await api("GET", `compositions/${id}/rtf`);
      if (!report) {
        node.textContent = "";
      } else if (report.age_sec > RTF_STALE_SEC) {
        node.className = "rtf";
        node.textContent = `rtf ${report.rtf.toFixed(3)}（最終: sim ${report.sim_sec.toFixed(1)} s / 実時間 ${report.wall_sec.toFixed(1)} s・停止中）`;
      } else {
        const idle = report.idle_percent;
        node.className = `rtf ${report.rtf < RTF_SLOW ? "slow" : "ok"}`;
        node.textContent = `rtf ${report.rtf.toFixed(3)}（sim ${report.sim_sec.toFixed(1)} s / 実時間 ${report.wall_sec.toFixed(1)} s）`
          + (idle === null ? "" : `  余裕 ${idle.toFixed(0)}%`)
          + (report.rtf < RTF_SLOW ? "  実時間に追いついていません" : idle !== null && idle < 10 ? "  限界に近い" : "");
      }
    } catch {
      node.textContent = "";
    }
  }
  if (id && !$("#tab-simulation").hidden) refreshViewer();  // started or stopped elsewhere too (the CLI)
  state.rtfTimer = setTimeout(pollRtf, 2000);
}

async function runCommand(command) {
  const id = $("#run-composition").value;
  if (!id) return;
  clearTimeout(state.pollTimer);
  $("#log").textContent = `$ ${command} --composition ${id}\n`;
  $("#progress-bar").style.width = "0";
  setRunning(true);
  try {
    const job = await api("POST", `compositions/${id}/${command}`);
    state.job = { id: job.id, lineCount: 0 };
    pollJob();
  } catch (error) {
    setStatus($("#progress-text"), error.message, "error");
    setRunning(false);
  }
}

// --- Flight (Drone flights) -------------------------------------------------------------
// A flight is the drones: section of a YAML file (apps/drone/drone_schedule.py).
// The editor works in heights above the top of the World under each point
// (ground or roof); the backend turns them into the World heights the
// schedule flies (POST worlds/<id>/flight-check) and checks every leg.

// A waypoint's wind / fault on the leg from it, and that leg's zone size.
const FLIGHT_EVENT_KEYS = ["wind", "fault", "zone_width_m", "zone_height_m"];

// The EAMS Hexa's spawn ground_clearance_m: its height when standing on a surface.
const HEXA_STAND_M = 0.5;
const FLIGHT_CHECK_DELAY_MS = 400;

function newFlightData(world, takeoff) {
  return {
    name: "", meta: { world, takeoff: takeoff || { east_m: 0, north_m: 0 } },
    drones: [{
      name: "Drone-1", start_delay_sec: 3, speed_m_s: 3, loop_count: 1,
      takeoff: { rise_m: 5, hold_sec: 2 }, waypoints: [], land: true,
    }],
  };
}

async function loadFlights() {
  try {
    state.flights = await api("GET", "flights");
  } catch (error) {
    state.flights = []; // the rest of Studio still works
    setStatus($("#flight-list-status"), `飛行計画を読み込めませんでした: ${error.message}`, "error");
  }
  renderFlightList();
}

function renderFlightList() {
  $("#flight-list").replaceChildren(...(state.flights || []).map((item) => el("li", {},
    el("button", {
      "aria-current": String(state.flight?.id === item.id),
      onclick: () => openFlight(item.id),
    }, item.name, el("span", { class: "meta" }, `${item.id}・${item.drones.join(", ")}${item.editable ? "" : "・例"}`)))));
}

const flightDrone = () => state.flight?.data.drones[state.flight.droneIndex];

// Ground heights under points (the top of the World: ground or roof), null where there is none.
async function flightGrounds(world, points) {
  if (!world || !points.length) return points.map(() => null);
  const checked = await api("POST", `worlds/${world}/flight-check`,
    { points: points.map((point) => ({ east_m: point.east_m, north_m: point.north_m, up_m: 0 })) });
  return checked.points.map((point) => point.ground_m);
}

// Turn a drone's schedule into the editor's model: waypoints with their height above the ground.
async function editableDrone(world, takeoff, drone) {
  const waypoints = drone.waypoints || [];
  const land = drone.land && typeof drone.land === "object" ? drone.land : null;
  const grounds = await flightGrounds(world, [takeoff, ...waypoints, ...(land ? [land] : [])]);
  const stand = (grounds[0] ?? 0) + HEXA_STAND_M;
  drone._points = waypoints.map((point, index) => {
    const ground = grounds[index + 1];
    const up = point.up_m ?? stand + (point.rise_m ?? 0);
    const agl = round2(up - (ground ?? 0));
    return {
      name: point.name || `p${index + 1}`, east_m: point.east_m, north_m: point.north_m,
      agl_m: agl, _read: { east_m: point.east_m, north_m: point.north_m, agl_m: agl, up_m: up },
      speed_m_s: point.speed_m_s ?? "", hold_sec: point.hold_sec ?? "", yaw_deg: point.yaw_deg ?? "",
      // The wind / fault on the leg from this point (apps/drone/flight_events.py), kept as read.
      ...Object.fromEntries(FLIGHT_EVENT_KEYS.filter((key) => point[key] !== undefined).map((key) => [key, point[key]])),
    };
  });
  drone._land = land
    ? { mode: "elsewhere", east_m: land.east_m, north_m: land.north_m, rise_m: land.rise_m ?? drone.takeoff?.rise_m ?? 5 }
    : { mode: drone.land === false ? "none" : "takeoff", east_m: takeoff.east_m + 10, north_m: takeoff.north_m, rise_m: drone.takeoff?.rise_m ?? 5 };
}

async function openFlight(id) {
  const status = $("#flight-status");
  try {
    const loaded = await api("GET", `flights/${id}`);
    const data = loaded.flight;
    data.meta = data.meta || {};
    // A flight written by hand names no World or takeoff point: those of a
    // Composition that flies it, else of the Composition open in Compose.
    const world = data.meta.world || loaded.suggested_world || state.current?.composition.world;
    data.meta.world = world;
    const placed = state.current?.composition.vehicles.find((vehicle) => data.drones.some((drone) => drone.name === vehicle.name));
    data.meta.takeoff = data.meta.takeoff || loaded.suggested_takeoff
      || (placed ? { east_m: placed.spawn.east_m, north_m: placed.spawn.north_m } : { east_m: 0, north_m: 0 });
    for (const drone of data.drones) await editableDrone(world, data.meta.takeoff, drone);
    state.flight = { id, editable: loaded.editable, savedId: loaded.editable ? id : null, data, droneIndex: 0,
      selected: -1, line: [], conflicts: [], checked: false, pick: null, route: loaded.route };
    renderFlightList();
    renderFlight();
    setStatus(status, loaded.editable ? (loaded.route ? "車のルートと同じファイルです。保存すると、車のルートはそのまま残ります（コメントは消えます）。" : "")
      : "例の飛行計画です。保存するとコピーが作られます。");
    await loadFlightWorld();
    checkFlightNow(state.flight);
  } catch (error) {
    setStatus(status, error.message, "error");
  }
}

function newFlight() {
  const world = state.current?.composition.world
    || (usableWorlds().find((item) => item.kind === "city") || usableWorlds()[0])?.id;
  const placed = state.current?.composition.vehicles.find((vehicle) => assetById(vehicle.asset)?.category === "drone");
  const data = newFlightData(world, placed ? { east_m: placed.spawn.east_m, north_m: placed.spawn.north_m } : null);
  if (placed) data.drones[0].name = placed.name;
  const drone = data.drones[0];
  drone._points = [];
  drone._land = { mode: "takeoff", east_m: data.meta.takeoff.east_m + 10, north_m: data.meta.takeoff.north_m, rise_m: 5 };
  state.flight = { id: "", editable: true, savedId: null, data, droneIndex: 0, selected: -1, line: [], conflicts: [],
    checked: true, pick: null };
  renderFlightList();
  renderFlight();
  setStatus($("#flight-status"), "");
  $("#flight-id").focus();
  loadFlightWorld().then(() => checkFlightNow(state.flight));
}

async function loadFlightWorld() {
  const worldId = state.flight?.data.meta.world;
  let hasMap = false;
  if (worldId && state.flightMap) {
    try {
      const info = await api("GET", `worlds/${worldId}`);
      hasMap = state.flightMap.setWorld(info);
      await state.flightView?.setWorld(info);
    } catch (error) {
      setStatus($("#flight-status"), error.message, "error");
    }
  }
  $("#flight-map").hidden = !hasMap;
  if (hasMap) {
    state.flightMap.show();
    state.footprints = state.footprints || {};
    if (!(worldId in state.footprints)) {
      try {
        state.footprints[worldId] = (await api("GET", `worlds/${worldId}/footprints`)).buildings;
      } catch {
        state.footprints[worldId] = [];
      }
    }
    state.flightMap.setFootprints(state.footprints[worldId], $("#flight-show-buildings").checked);
  }
  renderFlightViews();
}

// The flight's line in order, as the schedule flies it: takeoff stand, the
// climb, the waypoints (once more to the first for another round), and the
// landing (over it, then the stand).
function flightLine() {
  const flight = state.flight;
  const drone = flightDrone();
  const takeoff = flight.data.meta.takeoff;
  const rise = Number(drone.takeoff?.rise_m ?? 5);
  const line = [
    { east_m: takeoff.east_m, north_m: takeoff.north_m, agl_m: HEXA_STAND_M, stand: true, label: "T", kind: "takeoff" },
    { east_m: takeoff.east_m, north_m: takeoff.north_m, agl_m: HEXA_STAND_M + rise, label: "T", kind: "takeoff" },
    ...drone._points.map((point, index) => ({
      east_m: point.east_m, north_m: point.north_m, agl_m: Number(point.agl_m), label: String(index + 1),
      kind: "waypoint", index, name: point.name,
    })),
  ];
  const loops = drone.loop_count === "forever" ? 2 : Number(drone.loop_count || 1);
  if (loops > 1 && drone._points.length > 1) line.push({ ...line[2], again: true });
  const land = drone._land;
  if (land.mode === "takeoff") {
    line.push({ ...line[1] }, { ...line[0] });
  } else if (land.mode === "elsewhere") {
    const rise = Number(land.rise_m || 5);
    line.push(
      { east_m: land.east_m, north_m: land.north_m, agl_m: HEXA_STAND_M + rise, label: "L", kind: "land" },
      { east_m: land.east_m, north_m: land.north_m, agl_m: HEXA_STAND_M, stand: true, label: "L", kind: "land" },
    );
  }
  return line;
}

function flightEdited() {
  const flight = state.flight;
  if (!flight) return;
  flightDrone()._dirty = true;
  flight.checked = false;
  clearTimeout(state.flightCheckTimer);
  state.flightCheckTimer = setTimeout(() => checkFlightNow(flight), FLIGHT_CHECK_DELAY_MS);
}

async function checkFlightNow(flight) {
  if (!flight) return;
  const world = flight.data.meta.world;
  const line = flightLine();
  const version = (flight.checkVersion = (flight.checkVersion || 0) + 1);
  if (!world) return;
  let checked;
  try {
    checked = await api("POST", `worlds/${world}/flight-check`, {
      points: line.map(({ east_m, north_m, agl_m, stand }) => ({ east_m, north_m, agl_m, stand: Boolean(stand) })),
    });
  } catch (error) {
    if (state.flight === flight) setStatus($("#flight-status"), error.message, "error");
    return;
  }
  if (state.flight !== flight || flight.checkVersion !== version) return; // a newer edit supersedes it
  flight.line = line.map((point, index) => ({ ...point, ...checked.points[index] }));
  flight.conflicts = checked.conflicts;
  flight.checked = checked.checked;
  flight.uncheckable = !checked.checked;
  renderFlight();
}

function flightPointLabel(index) {
  const point = state.flight.line[index - 1];
  if (!point) return `点${index}`;
  if (point.kind === "waypoint") return `点${point.label}`;
  return point.kind === "takeoff" ? "離陸地点" : "着陸地点";
}

function renderFlightViews() {
  const flight = state.flight;
  if (!flight) return;
  const drone = flightDrone();
  const takeoff = flight.data.meta.takeoff;
  const markers = [
    { east_m: takeoff.east_m, north_m: takeoff.north_m, label: "T", kind: "takeoff", name: "離陸地点" },
    ...drone._points.map((point, index) => ({ ...point, label: String(index + 1), kind: "waypoint", index })),
  ];
  if (drone._land.mode === "elsewhere") {
    markers.push({ east_m: drone._land.east_m, north_m: drone._land.north_m, label: "L", kind: "land", name: "着陸地点" });
  }
  const line = flight.line.length ? flight.line : flightLine();
  const xy = line.map((point) => [point.east_m, point.north_m]);
  const blocked = flight.conflicts.map((conflict) => [xy[conflict.from - 1], xy[conflict.to - 1]]).filter(([a, b]) => a && b);
  const zones = flight.line.length && state.flightZoneTools ? state.flightZoneTools.flightZones(flight.line, drone._points, drone) : [];
  if (!$("#flight-map").hidden) state.flightMap?.setFlight(markers, xy, flight.selected, blocked, zones);
  if (flight.line.length) state.flightView?.setFlight(flight.line, flight.selected, flight.conflicts, zones);
}

function renderFlight() {
  const flight = state.flight;
  $(".flight-editor").hidden = !flight;
  if (!flight) return;
  const data = flight.data;
  const drone = flightDrone();
  $("#flight-delete").hidden = !flight.savedId;
  $("#flight-id").value = flight.id;
  $("#flight-name").value = data.name || "";
  const worldSelect = $("#flight-world");
  worldSelect.replaceChildren(
    el("option", { value: "" }, "（未設定）"),
    ...usableWorlds().map((world) => el("option", { value: world.id }, `${world.title}（${worldKindLabel(world.kind)}）`)));
  worldSelect.value = data.meta.world || "";
  const droneSelect = $("#flight-drone");
  droneSelect.replaceChildren(...data.drones.map((item, index) => el("option", { value: String(index) }, item.name)));
  droneSelect.value = String(flight.droneIndex);
  $("#flight-delay").value = drone.start_delay_sec ?? 5;
  $("#flight-speed").value = drone.speed_m_s ?? 2;
  $("#flight-loops").value = drone.loop_count === "forever" ? "" : drone.loop_count ?? 1;
  $("#flight-zone-width").value = drone.zone_width_m ?? "";
  $("#flight-zone-height").value = drone.zone_height_m ?? "";
  renderFlightPointEvents(drone, flight.selected);
  const land = drone._land;
  $("#flight-land").value = land.mode;
  for (const node of document.querySelectorAll(".flight-land-at")) node.hidden = land.mode !== "elsewhere";
  $("#flight-pick-takeoff").classList.toggle("active", flight.pick === "takeoff");
  $("#flight-pick-land").classList.toggle("active", flight.pick === "land");
  $("#flight-map-hint").textContent = flight.pick
    ? `地図をクリックして${flight.pick === "takeoff" ? "離陸" : "着陸"}地点を決めてください。`
    : "地図をクリックすると経由点を追加します。点はドラッグで移動、クリックで選択します。T は離陸地点、L は着陸地点です。";

  const ups = new Map(flight.line.filter((point) => point.kind === "waypoint" && !point.again).map((point) => [point.index, point]));
  const numberInput = (value, step, apply, blank = false) => el("input", {
    type: "number", step, value: value === "" || value === undefined ? "" : String(value), placeholder: blank ? "既定" : "",
    onchange: (event) => {
      const raw = event.target.value.trim();
      apply(blank && raw === "" ? "" : routeNumber(raw, 0));
      flightEdited();
      renderFlight();
    },
  });
  const heights = (from, to) => from?.up_m !== undefined && to?.up_m !== undefined
    ? `${from.up_m.toFixed(1)} → ${to.up_m.toFixed(1)}（地面 ${to.ground_m?.toFixed(1) ?? "?"}）` : "…";
  const endpointRow = (kind, cells) => el("tr", {
    class: `flight-endpoint${flight.selected === kind ? " selected" : ""}`,
    onclick: (event) => { if (!event.target.closest("input, button")) selectFlightPoint(kind); },
  }, ...cells.map((cell) => el("td", { class: typeof cell === "string" ? "meta" : "" }, cell)));

  // T: the takeoff stand and the climb (its height is the climb's top above the ground).
  const takeoff = data.meta.takeoff;
  const takeoffRow = endpointRow("takeoff", [
    el("span", { class: "flight-badge flight-takeoff" }, "T"), "離陸",
    numberInput(takeoff.east_m, "0.1", (value) => { takeoff.east_m = value; }),
    numberInput(takeoff.north_m, "0.1", (value) => { takeoff.north_m = value; }),
    numberInput(round2(HEXA_STAND_M + Number(drone.takeoff?.rise_m ?? 5)), "0.5", (value) => {
      drone.takeoff = { ...drone.takeoff, rise_m: Math.max(0.5, round2(value - HEXA_STAND_M)) };
    }),
    heights(flight.line[0], flight.line[1]),
    "—",
    numberInput(drone.takeoff?.hold_sec ?? 2, "0.5", (value) => { drone.takeoff = { ...drone.takeoff, hold_sec: Math.max(0, value) }; }),
    "—", "",
  ]);

  // L: over the landing point, then down on it.
  const over = flight.line.at(-2);
  const down = flight.line.at(-1);
  const landed = land.mode !== "none" && down?.kind !== "waypoint";
  const landRow = land.mode === "none"
    ? endpointRow("land", [el("span", { class: "flight-badge flight-land" }, "L"), "着陸しない", "", "", "", "", "", "", "", ""])
    : endpointRow("land", [
      el("span", { class: "flight-badge flight-land" }, "L"),
      land.mode === "takeoff" ? "離陸地点に戻る" : "着陸",
      land.mode === "takeoff" ? String(takeoff.east_m) : numberInput(land.east_m, "0.1", (value) => { land.east_m = value; }),
      land.mode === "takeoff" ? String(takeoff.north_m) : numberInput(land.north_m, "0.1", (value) => { land.north_m = value; }),
      land.mode === "takeoff" ? "離陸と同じ"
        : numberInput(round2(HEXA_STAND_M + Number(land.rise_m)), "0.5", (value) => { land.rise_m = Math.max(0.5, round2(value - HEXA_STAND_M)); }),
      landed ? heights(over, down) : "…",
      "—", "—", "—", "",
    ]);

  const waypointRows = drone._points.length ? drone._points.map((point, index) => {
    const cell = (key, step, blank = false) => el("td", {}, numberInput(point[key], step, (value) => { point[key] = value; }, blank));
    const resolved = ups.get(index);
    return el("tr", {
      class: index === flight.selected ? "selected" : "",
      onclick: (event) => { if (!event.target.closest("input, button")) selectFlightPoint(index); },
    },
      el("td", {}, String(index + 1)),
      el("td", {}, el("input", { class: "flight-name", value: point.name || "", onchange: (event) => { point.name = event.target.value.trim(); flightDrone()._dirty = true; renderFlight(); } })),
      cell("east_m", "0.1"), cell("north_m", "0.1"), cell("agl_m", "0.5"),
      el("td", { class: "meta" }, resolved?.up_m !== undefined ? `${resolved.up_m.toFixed(1)}（地面 ${resolved.ground_m?.toFixed(1) ?? "?"}）` : "…"),
      cell("speed_m_s", "0.1", true), cell("hold_sec", "0.5", true), cell("yaw_deg", "1", true),
      el("td", {}, el("button", {
        class: "icon", title: "削除", onclick: () => {
          drone._points.splice(index, 1);
          if (typeof flight.selected === "number") flight.selected = Math.min(flight.selected, drone._points.length - 1);
          flightEdited();
          renderFlight();
        },
      }, "✕")));
  }) : [el("tr", {}, el("td", { colspan: 10, class: "hint" }, "経由点がありません。地図をクリックして追加してください。"))];
  $("#flight-points tbody").replaceChildren(takeoffRow, ...waypointRows, landRow);

  const conflicts = $("#flight-conflicts");
  conflicts.hidden = !flight.conflicts.length && flight.checked && !flight.uncheckable;
  conflicts.replaceChildren(...(flight.uncheckable
    ? [el("li", {}, "この環境では建物との当たりを調べられません（MuJoCo Python がありません）。")]
    : flight.conflicts.length
      ? flight.conflicts.map((conflict) => el("li", {},
        `${flightPointLabel(conflict.from)} → ${flightPointLabel(conflict.to)}：ぶつかります（${conflict.at[0]}E, ${conflict.at[1]}N, 高度 ${conflict.at[2]} m、${conflict.geom.slice(0, 40)}）`))
      : flight.checked ? [] : [el("li", { class: "hint" }, "当たりをチェックしています…")]));
  renderFlightViews();
}

// The selected waypoint's wind / fault on the leg from it to the next point.
function renderFlightPointEvents(drone, selected) {
  const box = $("#flight-point-events");
  const point = typeof selected === "number" ? drone._points[selected] : null;
  box.hidden = !point;
  if (!point) return;
  const edited = () => { flightEdited(); renderFlight(); };
  const number = (label, value, step, placeholder, apply) => el("label", { class: "field" }, label, el("input", {
    type: "number", step, placeholder, value: value ?? "",
    onchange: (event) => { apply(event.target.value.trim() === "" ? undefined : Number(event.target.value)); edited(); },
  }));
  const wind = point.wind || {};
  // A direction typed before the speed waits in _windTowards (not saved).
  const towards = wind.towards_deg ?? point._windTowards;
  const setWind = (key, value) => {
    const next = { towards_deg: towards ?? 0, speed_m_s: wind.speed_m_s, [key]: value };
    point._windTowards = next.towards_deg;
    if (next.speed_m_s > 0) point.wind = { towards_deg: Number.isFinite(next.towards_deg) ? next.towards_deg : 0, speed_m_s: next.speed_m_s };
    else delete point.wind;
  };
  const rotorsText = point.fault ? point.fault.rotors.join(",") : "";
  const sizeHint = `空欄は共通（幅 ${drone.zone_width_m ?? 2} m・高さ ${drone.zone_height_m ?? 2} m）`;
  box.replaceChildren(
    el("h4", {}, `点${selected + 1}（${point.name}）から次の点までの区間`),
    el("div", { class: "row" },
      number("風の向き (°)", towards, "5", "0", (value) => setWind("towards_deg", value)),
      number("風速 (m/s)", wind.speed_m_s, "0.5", "なし", (value) => setWind("speed_m_s", value)),
      el("label", { class: "field" }, "故障ローター", el("input", {
        placeholder: "例: 0,2", value: rotorsText,
        onchange: (event) => {
          const rotors = [...new Set(event.target.value.split(/[,\s]+/).filter(Boolean).map(Number)
            .filter((rotor) => Number.isInteger(rotor) && rotor >= 0))].sort((a, b) => a - b);
          if (!rotors.length) delete point.fault;
          else point.fault = { rotors, scale: point.fault?.scale ?? 0 };
          edited();
        },
      })),
      number("出力 (0〜1)", point.fault?.scale, "0.1", "0", (value) => {
        if (point.fault) point.fault.scale = Math.min(1, Math.max(0, value ?? 0));
      }),
      number("箱の幅 (m)", point.zone_width_m, "0.5", String(drone.zone_width_m ?? 2), (value) => {
        if (value > 0) point.zone_width_m = value; else delete point.zone_width_m;
      }),
      number("箱の高さ (m)", point.zone_height_m, "0.5", String(drone.zone_height_m ?? 2), (value) => {
        if (value > 0) point.zone_height_m = value; else delete point.zone_height_m;
      })),
    el("p", { class: "hint" }, "風の向きは風が吹いていく向き（東 0°・反時計回り、北 90°）。風は箱の中にいる間だけ吹きます。"
      + "故障はローター番号（0 から、Viewer の故障パネルと同じ）と出力（0 で停止）で、箱に入ったら着陸まで続きます。" + sizeHint));
}

function selectFlightPoint(index) {
  if (!state.flight) return;
  state.flight.selected = index;
  renderFlight();
}

function addFlightPoint(east, north) {
  const drone = flightDrone();
  const last = drone._points.at(-1);
  drone._points.push({
    name: `p${drone._points.length + 1}`, east_m: round2(east), north_m: round2(north),
    agl_m: last ? last.agl_m : 10, speed_m_s: "", hold_sec: "", yaw_deg: "",
  });
  state.flight.selected = drone._points.length - 1;
  flightEdited();
  renderFlight();
}

function flightMapPicked(east, north) {
  const flight = state.flight;
  if (!flight) return;
  if (flight.pick === "takeoff") {
    flight.data.meta.takeoff = { east_m: round2(east), north_m: round2(north) };
  } else if (flight.pick === "land") {
    Object.assign(flightDrone()._land, { east_m: round2(east), north_m: round2(north) });
  } else {
    addFlightPoint(east, north);
    return;
  }
  flight.pick = null;
  flightEdited();
  renderFlight();
}

function flightMarkerMoved(marker, east, north) {
  const flight = state.flight;
  if (!flight) return;
  const place = { east_m: round2(east), north_m: round2(north) };
  if (marker.kind === "takeoff") {
    flight.data.meta.takeoff = place;
    flight.selected = "takeoff";
  } else if (marker.kind === "land") {
    Object.assign(flightDrone()._land, place);
    flight.selected = "land";
  } else {
    Object.assign(flightDrone()._points[marker.index], place);
    flight.selected = marker.index;
  }
  flightEdited();
  renderFlight();
}

// The schedule the Drone flies, from the editor's model and the latest check.
async function droneSchedule(world, takeoff, drone) {
  const { _points: points, _land: land, _dirty: dirty, ...schedule } = drone;
  if (!dirty) return schedule; // untouched: saved as it was read
  const state0 = state.flight;
  const index = state0.data.drones.indexOf(drone);
  const saved = state0.droneIndex;
  state0.droneIndex = index;
  const line = flightLine();
  state0.droneIndex = saved;
  const checked = await api("POST", `worlds/${world}/flight-check`, {
    points: line.map(({ east_m, north_m, agl_m, stand }) => ({ east_m, north_m, agl_m, stand: Boolean(stand) })),
  });
  const ups = new Map();
  line.forEach((point, at) => { if (point.kind === "waypoint" && !point.again) ups.set(point.index, checked.points[at].up_m); });
  schedule.waypoints = points.map((point, at) => {
    // A point left where it was keeps its height as read (no rounding through the height above the ground).
    const read = point._read;
    const kept = read && read.east_m === point.east_m && read.north_m === point.north_m && read.agl_m === Number(point.agl_m);
    const waypoint = { name: point.name || `p${at + 1}`, east_m: point.east_m, north_m: point.north_m,
      up_m: kept ? read.up_m : round2(ups.get(at)) };
    if (point.speed_m_s !== "" && point.speed_m_s !== undefined) waypoint.speed_m_s = Number(point.speed_m_s);
    if (point.hold_sec !== "" && point.hold_sec !== undefined && Number(point.hold_sec) > 0) waypoint.hold_sec = Number(point.hold_sec);
    if (point.yaw_deg !== "" && point.yaw_deg !== undefined) waypoint.yaw_deg = Number(point.yaw_deg);
    for (const key of FLIGHT_EVENT_KEYS) if (point[key] !== undefined) waypoint[key] = point[key];
    return waypoint;
  });
  if (land.mode === "elsewhere") {
    schedule.land = { east_m: land.east_m, north_m: land.north_m, up_m: round2(checked.points.at(-1).up_m), rise_m: Number(land.rise_m) };
  } else {
    schedule.land = land.mode !== "none";
  }
  return schedule;
}

async function saveFlight() {
  const flight = state.flight;
  if (!flight) return;
  const status = $("#flight-status");
  if (!flight.id) { setStatus(status, "ID を入力してください", "error"); return; }
  const data = flight.data;
  if (!data.meta.world) { setStatus(status, "World を選んでください", "error"); return; }
  setStatus(status, "検証中…");
  try {
    const drones = [];
    for (const drone of data.drones) drones.push(await droneSchedule(data.meta.world, data.meta.takeoff, drone));
    const body = { ...data, drones };
    await api("PUT", `flights/${flight.id}`, body);
    flight.editable = true;
    flight.savedId = flight.id;
    for (const drone of data.drones) drone._dirty = false;
    await loadFlights();
    renderEditor(); // Compose lists the new or renamed flight
    renderFlight();
    await checkFlightNow(flight);
    setStatus(status, flight.conflicts.length
      ? `保存しました。ただし ${flight.conflicts.length} 区間が建物などにぶつかります（赤）。点を動かすか高さを変えて、保存し直してください。`
      : "保存しました。建物などにぶつかる区間はありません。Compose のドローン（スケジュール）で、この飛行計画を選べます。",
    flight.conflicts.length ? "error" : "ok");
  } catch (error) {
    setStatus(status, error.message, "error");
  }
}

async function deleteFlight() {
  const flight = state.flight;
  if (!flight?.savedId) return;
  if (!window.confirm(`飛行計画「${flight.data.name || flight.savedId}」（${flight.savedId}）を削除しますか？\n元に戻せません。`)) return;
  try {
    await api("DELETE", `flights/${flight.savedId}`);
    state.flight = null;
    await loadFlights();
    renderEditor();
    renderFlight();
    setStatus($("#flight-list-status"), `飛行計画 ${flight.savedId} を削除しました。`, "ok");
  } catch (error) {
    setStatus($("#flight-status"), error.message, "error");
  }
}

async function initFlight() {
  const { FlightMapView, FlightView } = await import("./flight.js");
  state.flightZoneTools = await import("./flight_zones.js");
  state.flightMap = new FlightMapView($("#flight-map"), {
    onPick: flightMapPicked,
    onSelect: (marker) => selectFlightPoint(marker.kind === "waypoint" ? marker.index : marker.kind),
    onMove: flightMarkerMoved,
  });
  try {
    state.flightView = new FlightView($("#flight-3d"), {
      onSelect: (point) => selectFlightPoint(point.kind === "waypoint" ? point.index : point.kind),
    });
  } catch {
    state.flightView = null; // no WebGL: the map still edits the flight
  }
  $("#new-flight").addEventListener("click", newFlight);
  $("#flight-save").addEventListener("click", saveFlight);
  $("#flight-delete").addEventListener("click", deleteFlight);
  $("#flight-add-point").addEventListener("click", () => {
    if (!state.flight) return;
    const last = flightDrone()._points.at(-1) || state.flight.data.meta.takeoff;
    addFlightPoint(last.east_m + 5, last.north_m);
  });
  $("#flight-focus-all").addEventListener("click", () => state.flightView?.focusFlight());
  $("#flight-focus-point").addEventListener("click", () => {
    const flight = state.flight;
    if (!flight || flight.selected === -1) return;
    // T: the top of the climb; L: over the landing point.
    const at = flight.selected === "takeoff" ? 1
      : flight.selected === "land" ? flight.line.length - 2
        : flight.line.findIndex((point) => point.kind === "waypoint" && point.index === flight.selected);
    if (at >= 0) state.flightView?.focusPoint(at);
  });
  $("#flight-show-buildings").addEventListener("change", () => loadFlightWorld());
  for (const [selector, mode] of [["#flight-pick-takeoff", "takeoff"], ["#flight-pick-land", "land"]]) {
    $(selector).addEventListener("click", () => {
      if (!state.flight) return;
      state.flight.pick = state.flight.pick === mode ? null : mode;
      renderFlight();
    });
  }
  const bind = (selector, apply, edits = true) => $(selector).addEventListener("change", (event) => {
    if (!state.flight) return;
    apply(state.flight, event.target);
    if (edits) flightEdited();
    renderFlight();
  });
  bind("#flight-id", (flight, input) => { flight.id = input.value.trim(); }, false);
  bind("#flight-name", (flight, input) => { flight.data.name = input.value.trim(); }, false);
  bind("#flight-world", (flight, input) => {
    flight.data.meta.world = input.value || undefined;
    loadFlightWorld();
  });
  bind("#flight-drone", (flight, input) => { flight.droneIndex = Number(input.value); flight.selected = -1; });
  bind("#flight-delay", (flight, input) => { flightDrone().start_delay_sec = Math.max(0, routeNumber(input.value, 5)); });
  bind("#flight-speed", (flight, input) => { flightDrone().speed_m_s = Math.max(0.1, routeNumber(input.value, 2)); });
  bind("#flight-loops", (flight, input) => { flightDrone().loop_count = Math.max(1, Math.round(routeNumber(input.value, 1))); });
  bind("#flight-land", (flight, input) => { flightDrone()._land.mode = input.value; });
  for (const [selector, key] of [["#flight-zone-width", "zone_width_m"], ["#flight-zone-height", "zone_height_m"]]) {
    bind(selector, (flight, input) => {
      const value = Number(input.value);
      if (input.value.trim() === "" || !(value > 0)) delete flightDrone()[key];
      else flightDrone()[key] = value;
    });
  }
}

// Compose: a Drone's schedule param picks a flight; the flight's takeoff point
// is where the editor checked it from, so the placement is offered to follow it.
function flightFor(value) {
  return (state.flights || []).find((flight) => flight.reference === value || flight.path === value);
}

function flightParamField(vehicle, name, definition) {
  const composition = state.current.composition;
  const value = vehicle.params[name] ?? "";
  const chosen = value ? flightFor(value) : null;
  const ordered = [...(state.flights || [])].sort((a, b) =>
    Number(b.world === composition.world) - Number(a.world === composition.world) || a.name.localeCompare(b.name));
  const select = el("select", {
    onchange: (event) => {
      if (event.target.value) vehicle.params[name] = event.target.value;
      else delete vehicle.params[name];
      renderEditor();
    },
  },
    el("option", { value: "" }, "（飛行計画を選択）"),
    value && !chosen ? el("option", { value }, `（現在）${value}`) : null,
    ...ordered.map((item) => el("option", { value: item.reference },
      `${item.name}（${item.id}）${item.world && item.world !== composition.world ? "・別の World" : ""}${item.drones.includes(vehicle.name) ? "" : "・このドローンの名前がありません"}`)));
  select.value = chosen ? chosen.reference : value;
  const edit = chosen ? el("button", {
    class: "secondary", onclick: async () => { showTab("flight"); await openFlight(chosen.id); },
  }, "飛行計画を編集") : null;
  const notes = [];
  if (chosen && !chosen.drones.includes(vehicle.name)) {
    notes.push(el("span", { class: "hint error" }, `この飛行計画に ${vehicle.name} の項目がありません（${chosen.drones.join(", ")}）。`));
  }
  const takeoff = chosen?.takeoff;
  if (takeoff && Math.hypot(takeoff.east_m - vehicle.spawn.east_m, takeoff.north_m - vehicle.spawn.north_m) > 0.5) {
    notes.push(el("span", { class: "hint error" },
      `飛行計画の離陸地点（${takeoff.east_m}, ${takeoff.north_m}）と配置が違います。航路のチェックは離陸地点からしています。`,
      el("button", {
        class: "secondary", onclick: () => {
          vehicle.spawn.east_m = takeoff.east_m;
          vehicle.spawn.north_m = takeoff.north_m;
          vehicle._ground = undefined;
          renderEditor();
        },
      }, "配置を離陸地点に合わせる")));
  }
  return el("div", { class: "field" }, `${name}${definition.required ? " *" : ""}`, el("div", { class: "row" }, select, edit), ...notes);
}

// --- Start ----------------------------------------------------------------------------

async function main() {
  for (const button of document.querySelectorAll(".tabs button")) button.addEventListener("click", () => showTab(button.dataset.tab));
  $("#new-composition").addEventListener("click", () => { if (confirmDiscard()) newComposition(); });
  $("#to-simulation").addEventListener("click", () => showTab("simulation"));
  $("#run-open-compose").addEventListener("click", openRunCompositionInCompose);
  $("#run-unsaved-compose").addEventListener("click", () => showTab("compose"));
  // Keep the model current so re-rendering the editor never loses an edit.
  $("#composition-id").addEventListener("input", (event) => {
    if (state.current) state.current.id = event.target.value.trim();
  });
  $("#world-select").addEventListener("change", (event) => {
    if (!state.current) return;
    state.current.composition.world = event.target.value;
    for (const vehicle of state.current.composition.vehicles) { vehicle._ground = undefined; vehicle._heightError = false; }
    renderEditor();
    loadWorld();
  });
  for (const button of document.querySelectorAll("#placement-views button")) {
    button.addEventListener("click", () => showPlacementView(button.dataset.view));
  }
  $("#focus-selected").addEventListener("click", () => {
    showPlacementView("three");
    state.placement?.focusVehicle(state.selected);
  });
  $("#focus-overview").addEventListener("click", () => {
    showPlacementView("three");
    state.placement?.overview();
  });
  $("#yaw-left").addEventListener("click", () => turnSelected(15));
  $("#yaw-right").addEventListener("click", () => turnSelected(-15));
  $("#add-vehicle").addEventListener("click", addVehicle);
  $("#city-new").addEventListener("click", newCity);
  $("#city-stop").addEventListener("click", stopEnvironmentStudio);
  $("#import-zip").addEventListener("click", () => $("#import-zip-input").click());
  $("#import-folder").addEventListener("click", () => $("#import-folder-input").click());
  $("#import-zip-input").addEventListener("change", (event) => {
    const [file] = event.target.files;
    event.target.value = "";
    if (file) importZip(file);
  });
  $("#import-folder-input").addEventListener("change", (event) => {
    const files = [...event.target.files];
    event.target.value = "";
    if (files.length) importFolder(files);
  });
  $("#import-finish").addEventListener("click", finishImport);
  $("#import-cancel").addEventListener("click", cancelImport);
  $("#cache-refresh").addEventListener("click", loadCache);
  $("#cache-prune").addEventListener("click", pruneCache);
  $("#save-composition").addEventListener("click", saveComposition);
  $("#run-composition").addEventListener("change", (event) => {
    rememberComposition(event.target.value);
    renderUnsavedNotice();
    refreshRunPlan();
    pollRtf();
  });
  for (const button of document.querySelectorAll("[data-command]")) button.addEventListener("click", () => runCommand(button.dataset.command));

  state.assets = await api("GET", "assets");
  renderAssets();
  await initPlacement();
  await initRoute();
  await initFlight();
  await loadScenarios();
  await loadFlights();
  await loadCompositions();
  // Reopen the Composition used last (in Compose or Simulation), else the first one.
  const last = rememberedComposition();
  const initial = state.compositions.find((item) => item.id === last) || state.compositions[0];
  if (initial) await openComposition(initial.id);
  else newComposition();
  let tab = "compose";
  try { tab = localStorage.getItem("urban-studio-tab") || tab; } catch { /* storage may be unavailable */ }
  showTab(tab);
  if (tab !== "city") pollCities(); // keeps registering the Cities Environment Studio writes while another tab is open
  pollRtf();
}

main().catch((error) => {
  document.body.prepend(el("p", { class: "status error", style: "padding: 12px 20px" }, `Urban Studio を読み込めませんでした: ${error.message}`));
});
