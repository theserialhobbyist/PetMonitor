/**
 * PetMonitor Dashboard
 *
 * Connects to Firebase Firestore for live sensor data and lets the user
 * adjust alert thresholds. Critical alerts are delivered by the device
 * itself over data (Pushover / ntfy / email), so this dashboard is
 * read/configure only.
 */

// Firebase is already initialized in auth.js (which loads first).
const DEVICE_ID = self.PETMONITOR_DEVICE_ID;
const db = firebase.firestore();
const storage = firebase.storage();

// --- DOM Elements ---
const statusEl = document.getElementById("status");
const tempEl = document.getElementById("temp");
const tempCEl = document.getElementById("temp-c");
const humidityEl = document.getElementById("humidity");
const pressureEl = document.getElementById("pressure");
const lastUpdateEl = document.getElementById("last-update");

// Helper: extract a JS Date from a Firestore field (handles both
// Timestamp objects and ISO string values)
function toDate(field) {
  if (!field) return null;
  if (typeof field.toDate === "function") return field.toDate();
  if (typeof field === "string") return new Date(field);
  if (field.seconds) return new Date(field.seconds * 1000);
  return null;
}

// --- History Chart ---
const ctx = document.getElementById("history-chart").getContext("2d");
const chart = new Chart(ctx, {
  type: "line",
  data: {
    datasets: [
      {
        label: "Temperature (°F)",
        borderColor: "#e74c3c",
        backgroundColor: "rgba(231,76,60,0.1)",
        yAxisID: "y",
        tension: 0.3,
        pointRadius: 0,
        data: [],
      },
      {
        label: "Humidity (%)",
        borderColor: "#3498db",
        backgroundColor: "rgba(52,152,219,0.1)",
        yAxisID: "y1",
        tension: 0.3,
        pointRadius: 0,
        data: [],
      },
    ],
  },
  options: {
    responsive: true,
    interaction: { mode: "index", intersect: false },
    scales: {
      x: {
        type: "time",
        time: { unit: "hour", displayFormats: { hour: "ha" } },
        title: { display: false },
      },
      y: {
        position: "left",
        title: { display: true, text: "°F" },
      },
      y1: {
        position: "right",
        title: { display: true, text: "% RH" },
        min: 0,
        max: 100,
        grid: { drawOnChartArea: false },
      },
    },
    plugins: {
      legend: { position: "bottom" },
    },
  },
});

// --- Live Readings (Firestore onSnapshot) ---
function subscribeLiveReadings() {
  const readingsRef = db
    .collection("devices")
    .doc(DEVICE_ID)
    .collection("readings")
    .orderBy("timestamp", "desc")
    .limit(1);

  readingsRef.onSnapshot((snapshot) => {
    if (snapshot.empty) return;
    const data = snapshot.docs[0].data();
    const ts = toDate(data.timestamp);

    tempEl.textContent = `${data.temperature_f.toFixed(1)}°F`;
    tempCEl.textContent = `${data.temperature_c.toFixed(1)}°C`;
    humidityEl.textContent = `${data.humidity.toFixed(1)}%`;
    pressureEl.textContent = `${data.pressure_hpa.toFixed(1)} hPa`;

    if (ts) {
      lastUpdateEl.textContent = ts.toLocaleTimeString();
      updateStatus(ts);
    }
  });
}

function updateStatus(lastSeen) {
  const ageMs = Date.now() - lastSeen.getTime();
  if (ageMs < 120_000) {
    statusEl.textContent = "Online";
    statusEl.className = "status online";
  } else if (ageMs < 600_000) {
    statusEl.textContent = "Stale";
    statusEl.className = "status stale";
  } else {
    statusEl.textContent = "Offline";
    statusEl.className = "status offline";
  }
}

// --- 24-Hour History ---
function loadHistory() {
  const since = new Date(Date.now() - 24 * 60 * 60 * 1000);

  db.collection("devices")
    .doc(DEVICE_ID)
    .collection("readings")
    .where("timestamp", ">", since)
    .orderBy("timestamp", "asc")
    .get()
    .then((snapshot) => {
      const tempData = [];
      const humData = [];

      snapshot.forEach((doc) => {
        const d = doc.data();
        const ts = toDate(d.timestamp);
        if (!ts) return;
        tempData.push({ x: ts, y: d.temperature_f });
        humData.push({ x: ts, y: d.humidity });
      });

      chart.data.datasets[0].data = tempData;
      chart.data.datasets[1].data = humData;
      chart.update();
    })
    .catch((err) => console.error("History load error:", err));
}

// --- Photos (optional camera feature) ---
// Metadata docs store only the Storage path; we resolve a private,
// short-lived download URL via the Storage SDK (respects storage.rules).
function loadLatestPhoto() {
  db.collection("devices")
    .doc(DEVICE_ID)
    .collection("photos")
    .orderBy("timestamp", "desc")
    .limit(1)
    .get()
    .then((snapshot) => {
      if (snapshot.empty) return;
      const data = snapshot.docs[0].data();
      return storage.ref(data.path).getDownloadURL().then((url) => {
        const img = document.getElementById("latest-photo");
        const caption = document.getElementById("latest-photo-caption");
        const ts = toDate(data.timestamp);
        img.src = url;
        caption.textContent = ts ? ts.toLocaleString() : "";
        document.getElementById("latest-photo-section").hidden = false;
        // A photo exists -> the camera feature is in use; show the toggle even
        // if the user has never flipped it (photosEnabled still unset).
        showPhotoToggle();
      });
    })
    .catch((err) => console.error("Latest photo load error:", err));
}

function loadPhotoGallery() {
  db.collection("devices")
    .doc(DEVICE_ID)
    .collection("photos")
    .orderBy("timestamp", "desc")
    .limit(12)
    .get()
    .then((snapshot) => {
      if (snapshot.empty) return;
      const gallery = document.getElementById("photo-gallery");
      gallery.innerHTML = "";

      const urlPromises = snapshot.docs.map((doc) => {
        const data = doc.data();
        return storage
          .ref(data.path)
          .getDownloadURL()
          .then((url) => ({ url, ts: toDate(data.timestamp) }))
          .catch(() => null);
      });

      Promise.all(urlPromises).then((items) => {
        items.forEach((item) => {
          if (!item) return;
          const fig = document.createElement("figure");
          fig.className = "gallery-item";
          const img = document.createElement("img");
          img.src = item.url;
          img.alt = "Pet photo";
          img.loading = "lazy";
          const cap = document.createElement("figcaption");
          cap.textContent = item.ts ? item.ts.toLocaleString() : "";
          fig.appendChild(img);
          fig.appendChild(cap);
          gallery.appendChild(fig);
        });
        if (gallery.children.length > 0) {
          document.getElementById("gallery-section").hidden = false;
        }
      });
    })
    .catch((err) => console.error("Photo gallery load error:", err));
}

// --- Settings ---
function loadSettings() {
  db.collection("devices")
    .doc(DEVICE_ID)
    .get()
    .then((doc) => {
      const cfg = doc.data()?.config;
      if (cfg) {
        document.getElementById("temp-high").value = cfg.tempHighF || 85;
        document.getElementById("temp-low").value = cfg.tempLowF || 40;
        document.getElementById("humidity-high").value = cfg.humidityHigh || 85;

        // Photo toggle: reflect the saved value (default ON if unset). The
        // device omits this field unless the dashboard has written it, so a
        // present field is also our signal that the camera feature is in use.
        if (cfg.photosEnabled !== undefined) {
          document.getElementById("photos-enabled").checked = !!cfg.photosEnabled;
          showPhotoToggle();
        }
      }
    });
}

// Reveal the photo toggle UI (called when we have evidence the camera
// feature exists: a saved photosEnabled flag or an actual photo).
function showPhotoToggle() {
  document.getElementById("photos-toggle-row").hidden = false;
  document.getElementById("photos-toggle-hint").hidden = false;
}

// Save the photo toggle immediately on change (merge so thresholds and any
// other config fields are preserved).
document.getElementById("photos-enabled").addEventListener("change", (e) => {
  const enabled = e.target.checked;
  db.collection("devices")
    .doc(DEVICE_ID)
    .set({ config: { photosEnabled: enabled } }, { merge: true })
    .catch((err) => {
      alert("Failed to update photo setting: " + err.message);
      e.target.checked = !enabled; // revert on failure
    });
});

document.getElementById("settings-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const newConfig = {
    tempHighF: Number(document.getElementById("temp-high").value),
    tempLowF: Number(document.getElementById("temp-low").value),
    humidityHigh: Number(document.getElementById("humidity-high").value),
  };

  db.collection("devices")
    .doc(DEVICE_ID)
    .set({ config: newConfig }, { merge: true })
    .then(() => alert("Settings saved."))
    .catch((err) => alert("Failed to save: " + err.message));
});

// --- Start: only run data-driven code once the user is authenticated. ---
window.petmonitorReady.then(() => {
  subscribeLiveReadings();
  loadHistory();
  setInterval(loadHistory, 5 * 60 * 1000); // refresh history every 5 min
  loadSettings();

  // Photos (no-op if the camera feature is disabled / no photos exist).
  loadLatestPhoto();
  loadPhotoGallery();
  setInterval(() => {
    loadLatestPhoto();
    loadPhotoGallery();
  }, 5 * 60 * 1000);
});
