const DATA_PATH = "https://cdn.jsdelivr.net/gh/ofrohn/d3-celestial@master/data/";
const HIGHLIGHT_COLOUR = "#e95420";
const HORIZON_COLOUR = "#888888";
const LOW_ALTITUDE_COLOUR = "rgba(255, 0, 0, 0.3)";
const LOW_ALTITUDE_DEG = 30;

const SITES = [
  {
    id: "onething",
    name: "One Thing Observatories",
    location: "Hebei, China",
    latitude: 40.522838,
    longitude: 117.655587,
    elevation_m: 4205,
  },
  {
    id: "starfront",
    name: "Star Front",
    location: "Texas, USA",
    latitude: 31.547534262776576,
    longitude: -99.38183622171117,
    elevation_m: 4205,
  },
];

let TARGETS = [];

const DEEP_SKY_CATEGORIES = [
  { name: "Galaxy", icon: "img/galaxy.png", types: ["Galaxy"] },
  { name: "Star Cluster", icon: "img/star-cluster.png", types: ["Star cluster"] },
  { name: "Nebula", icon: "img/nebula.png", types: ["Nebula"] },
];

const PAGE_SIZE = 3;
const MAX_TARGETS = 15;

const state = {
  site: SITES[0],
  time: new Date(),
  selected: null,
};

const picker = {
  category: null,
  all: [],
  pool: [],
  visible: [],
};

const els = {
  siteSelect: document.getElementById("site-select"),
  siteDetails: document.getElementById("site-details"),
  obsTime: document.getElementById("obs-time"),
  targetCategories: document.getElementById("target-categories"),
  targetResults: document.getElementById("target-results"),
  targetHeading: document.getElementById("target-heading"),
  targetList: document.getElementById("target-list"),
  targetDifferent: document.querySelector(".js-target-different"),
  targetShuffle: document.querySelector(".js-target-shuffle"),
  targetMore: document.querySelector(".js-target-more"),
  skyInfo: document.getElementById("sky-info"),
  generate: document.getElementById("generate-json"),
  jsonStatus: document.getElementById("json-status"),
  jsonOutput: document.getElementById("json-output"),
};

function toRadians(degrees) {
  return (degrees * Math.PI) / 180;
}

function toDegrees(radians) {
  return (radians * 180) / Math.PI;
}

function normaliseDegrees(degrees) {
  return ((degrees % 360) + 360) % 360;
}

function wrapLongitude(degrees) {
  return normaliseDegrees(degrees + 180) - 180;
}

function round(value, places) {
  const factor = Math.pow(10, places);
  return Math.round(value * factor) / factor;
}

function pad(value) {
  return String(value).padStart(2, "0");
}

function formatHours(hours) {
  const h = Math.floor(hours);
  const m = Math.floor((hours - h) * 60);
  return `${pad(h)}h ${pad(m)}m`;
}

function localSiderealTimeDeg(date, longitude) {
  const julianDate = date.getTime() / 86400000 + 2440587.5;
  const days = julianDate - 2451545.0;
  const gmst = normaliseDegrees(280.46061837 + 360.98564736629 * days);
  return normaliseDegrees(gmst + longitude);
}

function altitudeDeg(ra, dec, site, lst) {
  const hourAngle = toRadians(lst - ra);
  const lat = toRadians(site.latitude);
  const decRad = toRadians(dec);
  const sinAlt =
    Math.sin(lat) * Math.sin(decRad) +
    Math.cos(lat) * Math.cos(decRad) * Math.cos(hourAngle);
  return toDegrees(Math.asin(Math.max(-1, Math.min(1, sinAlt))));
}

function altitudePointEquatorial(azimuthDeg, altitude, site, lst) {
  const az = toRadians(azimuthDeg);
  const alt = toRadians(altitude);
  const lat = toRadians(site.latitude);
  const dec = Math.asin(Math.sin(lat) * Math.sin(alt) + Math.cos(lat) * Math.cos(alt) * Math.cos(az));
  const hourAngle = Math.atan2(
    -Math.sin(az) * Math.cos(alt),
    Math.cos(lat) * Math.sin(alt) - Math.sin(lat) * Math.cos(alt) * Math.cos(az)
  );
  return {
    ra: wrapLongitude(lst - toDegrees(hourAngle)),
    dec: toDegrees(dec),
  };
}

function traceAltitudeCircle(ctx, altitude, site, lst) {
  for (let az = 0; az <= 360; az += 2) {
    const point = altitudePointEquatorial(az, altitude, site, lst);
    const p = Celestial.mapProjection([point.ra, point.dec]);
    if (az === 0) {
      ctx.moveTo(p[0], p[1]);
    } else {
      ctx.lineTo(p[0], p[1]);
    }
  }
}

function drawOverlay() {
  const ctx = Celestial.context;
  if (!ctx) return;

  const lst = localSiderealTimeDeg(state.time, state.site.longitude);

  ctx.save();

  ctx.beginPath();
  traceAltitudeCircle(ctx, LOW_ALTITUDE_DEG, state.site, lst);
  traceAltitudeCircle(ctx, 0, state.site, lst);
  ctx.fillStyle = LOW_ALTITUDE_COLOUR;
  ctx.fill("evenodd");

  ctx.beginPath();
  traceAltitudeCircle(ctx, 0, state.site, lst);
  ctx.setLineDash([4, 6]);
  ctx.strokeStyle = HORIZON_COLOUR;
  ctx.lineWidth = 1;
  ctx.stroke();
  ctx.setLineDash([]);

  const target = state.selected;
  if (target) {
    const coords = [wrapLongitude(target.ra), target.dec];
    if (Celestial.clip(coords)) {
      const p = Celestial.mapProjection(coords);
      ctx.beginPath();
      ctx.arc(p[0], p[1], 14, 0, 2 * Math.PI);
      ctx.strokeStyle = HIGHLIGHT_COLOUR;
      ctx.lineWidth = 2.5;
      ctx.stroke();

      ctx.font = "14px Ubuntu, sans-serif";
      ctx.fillStyle = HIGHLIGHT_COLOUR;
      ctx.textBaseline = "middle";
      ctx.fillText(`${target.name}`, p[0] + 20, p[1]);
    }
  }

  ctx.restore();
}

function recentreMap() {
  const lst = localSiderealTimeDeg(state.time, state.site.longitude);
  Celestial.rotate({
    center: [wrapLongitude(lst), state.site.latitude, 0],
    disableAnimations: true,
  });
}

function syncCelestial() {
  Celestial.skyview({
    date: state.time,
    location: [state.site.latitude, state.site.longitude],
    timezone: 0,
  });
  recentreMap();
}

function renderSiteDetails() {
  const site = state.site;
  els.siteDetails.textContent = `${site.location} · ${site.latitude}°, ${site.longitude}° · ${site.elevation_m} m`;
}

function renderSkyInfo() {
  const lst = localSiderealTimeDeg(state.time, state.site.longitude);
  const zenithRa = formatHours(lst / 15);
  const parts = [
    `Local sidereal time ${zenithRa}`,
    `zenith at RA ${zenithRa}, Dec ${round(state.site.latitude, 2)}°`,
    "Dashed line marks the horizon, red ring marks 0–30° altitude.",
  ];
  if (state.selected) {
    const alt = altitudeDeg(state.selected.ra, state.selected.dec, state.site, lst);
    const visibility = alt > 0 ? "above" : "below";
    parts.push(`${state.selected.id} is ${round(alt, 1)}° altitude (${visibility} the horizon).`);
  }
  els.skyInfo.textContent = parts.join(" · ");
}

function categoryTargets(category) {
  return TARGETS.filter((target) => category.types.includes(target.type));
}

function visibleTargets(targets) {
  const lst = localSiderealTimeDeg(state.time, state.site.longitude);
  return targets.filter((target) => altitudeDeg(target.ra, target.dec, state.site, lst) > LOW_ALTITUDE_DEG);
}

function shuffled(list) {
  return [...list].sort(() => Math.random() - 0.5);
}

function refreshPicker(count) {
  picker.pool = visibleTargets(picker.all);
  picker.visible = picker.pool.slice(0, count);
}

function renderCategories() {
  els.targetCategories.innerHTML = "";

  DEEP_SKY_CATEGORIES.forEach((category) => {
    if (visibleTargets(categoryTargets(category)).length === 0) return;

    const button = document.createElement("button");
    button.type = "button";
    button.className = "p-button--base target-tile";

    const icon = document.createElement("img");
    icon.src = category.icon;
    icon.alt = "";

    const label = document.createElement("span");
    label.textContent = category.name;

    button.append(icon, label);
    button.addEventListener("click", () => openCategory(category));
    els.targetCategories.append(button);
  });
}

function openCategory(category) {
  picker.category = category;
  picker.all = categoryTargets(category);
  refreshPicker(PAGE_SIZE);
  els.targetHeading.textContent = category.name;
  els.targetCategories.hidden = true;
  els.targetResults.hidden = false;
  renderTargetList();
}

function closeCategory() {
  picker.category = null;
  els.targetResults.hidden = true;
  els.targetCategories.hidden = false;
}

function shuffleTargets() {
  picker.all = shuffled(categoryTargets(picker.category));
  refreshPicker(PAGE_SIZE);
  renderTargetList();
}

function loadMoreTargets() {
  const count = Math.min(picker.visible.length + PAGE_SIZE, picker.pool.length, MAX_TARGETS);
  picker.visible = picker.pool.slice(0, count);
  renderTargetList();
}

function renderTargetList() {
  const lst = localSiderealTimeDeg(state.time, state.site.longitude);
  els.targetList.innerHTML = "";
  els.targetMore.hidden = picker.visible.length >= Math.min(picker.pool.length, MAX_TARGETS);

  picker.visible.forEach((target) => {
    const alt = altitudeDeg(target.ra, target.dec, state.site, lst);
    const isSelected = state.selected && state.selected.id === target.id;

    const item = document.createElement("li");
    item.className = "p-list__item";

    const button = document.createElement("button");
    button.type = "button";
    button.className = "p-button--base u-no-margin--bottom";
    button.setAttribute("aria-pressed", String(Boolean(isSelected)));
    button.dataset.id = target.id;

    const title = document.createElement("strong");
    title.textContent = `${target.id} · ${target.name}`;

    const meta = document.createElement("span");
    meta.className = "target-meta";
    meta.textContent = `${target.type} · alt ${round(alt, 0)}°`;

    button.append(title, meta);
    button.addEventListener("click", () => selectTarget(target));
    item.append(button);
    els.targetList.append(item);
  });

  if (picker.visible.length === 0) {
    const item = document.createElement("li");
    item.className = "p-list__item";
    item.textContent = `No targets above ${LOW_ALTITUDE_DEG}° at this site and time.`;
    els.targetList.append(item);
  }
}

function selectTarget(target) {
  state.selected = target;
  renderTargetList();
  renderSkyInfo();
  Celestial.redraw();
}

function updateSky() {
  syncCelestial();
  renderCategories();
  if (picker.category) {
    refreshPicker(Math.max(PAGE_SIZE, picker.visible.length));
    renderTargetList();
  }
  renderSkyInfo();
  Celestial.redraw();
}

function buildObservationRequest() {
  const site = state.site;
  const target = state.selected;
  const lst = localSiderealTimeDeg(state.time, site.longitude);
  const alt = altitudeDeg(target.ra, target.dec, site, lst);

  return {
    request_type: "deep_sky_observation",
    generated_at: new Date().toISOString(),
    site: {
      id: site.id,
      name: site.name,
      location: site.location,
      latitude_deg: site.latitude,
      longitude_deg: site.longitude,
      elevation_m: site.elevation_m,
    },
    observation_time_utc: state.time.toISOString(),
    local_sidereal_time_hours: round(lst / 15, 4),
    target: {
      id: target.id,
      name: target.name,
      object_type: target.type,
      right_ascension_deg: round(normaliseDegrees(target.ra), 4),
      declination_deg: round(target.dec, 4),
      altitude_deg: round(alt, 2),
      above_horizon: alt > 0,
    },
  };
}

function generateSummary() {
  if (!state.selected) {
    els.jsonStatus.textContent = "Select a deep sky target first.";
    return;
  }
  const request = buildObservationRequest();
  els.jsonOutput.textContent = JSON.stringify(request, null, 2);
  els.jsonStatus.textContent = `Summary created for ${state.selected.id} at ${state.site.name}.`;
}

function populateSites() {
  SITES.forEach((site) => {
    const option = document.createElement("option");
    option.value = site.id;
    option.textContent = site.name;
    els.siteSelect.append(option);
  });
  els.siteSelect.value = state.site.id;
}

function fitSkyMap() {
  const map = document.getElementById("celestial-map");
  const available = window.innerHeight - map.getBoundingClientRect().top - 16;
  map.style.maxWidth = `${Math.max(available, 320)}px`;
}

function initMap() {
  Celestial.display({
    width: 0,
    interactive: false,
    projection: "stereographic",
    transform: "equatorial",
    orientationfixed: true,
    form: false,
    follow: "center",
    container: "celestial-map",
    datapath: DATA_PATH,
    stars: { limit: 6, data: "stars.6.json" },
    dsos: { show: false, limit: 6, data: "dsos.6.json" },
    planets : {show:true, which: ["lun", "mar", "jup", "sat", "ura", "nep"]},
    constellations: { names: true, lines: true },
    mw: { show: true },
  });
  Celestial.addCallback(drawOverlay);
  syncCelestial();
}

function setupLayout() {
  const navigation = document.querySelector(".l-navigation");
  const aside = document.getElementById("target-aside");

  document.querySelector(".js-menu-toggle").addEventListener("click", () => {
    navigation.classList.toggle("is-collapsed");
  });

  document.querySelector(".js-menu-close").addEventListener("click", () => {
    navigation.classList.add("is-collapsed");
  });

  navigation.querySelectorAll("a").forEach((link) => {
    link.addEventListener("click", () => navigation.classList.add("is-collapsed"));
  });

  document.querySelectorAll(".js-aside-open").forEach((button) => {
    button.addEventListener("click", () => aside.classList.remove("is-collapsed"));
  });

  document.querySelector(".js-aside-close").addEventListener("click", () => {
    aside.classList.add("is-collapsed");
  });
}

async function loadTargets() {
  const response = await fetch("js/targets.json");
  TARGETS = await response.json();
}

async function init() {
  await loadTargets();
  setupLayout();
  populateSites();
  els.obsTime.value = state.time.toISOString().slice(0, 16);
  renderSiteDetails();
  renderCategories();
  renderSkyInfo();
  fitSkyMap();
  window.addEventListener("resize", fitSkyMap);
  initMap();

  els.siteSelect.addEventListener("change", (event) => {
    state.site = SITES.find((site) => site.id === event.target.value);
    renderSiteDetails();
    updateSky();
  });

  els.obsTime.addEventListener("change", (event) => {
    const parsed = new Date(`${event.target.value}Z`);
    if (isNaN(parsed)) return;
    state.time = parsed;
    updateSky();
  });

  els.targetDifferent.addEventListener("click", closeCategory);
  els.targetShuffle.addEventListener("click", shuffleTargets);
  els.targetMore.addEventListener("click", loadMoreTargets);
  els.generate.addEventListener("click", generateSummary);
}

init();
