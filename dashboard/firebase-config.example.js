/**
 * PetMonitor dashboard configuration template.
 *
 * Copy this file to "firebase-config.js" and fill in your own values:
 *   cp firebase-config.example.js firebase-config.js
 *
 * firebase-config.js is git-ignored so your project details are not
 * committed, but it IS deployed to Firebase Hosting with the rest of the
 * dashboard. The Firebase *web* config below is not secret -- it is safe
 * to expose in client code as long as your Firestore/Storage security
 * rules require authentication (see firestore.rules / storage.rules).
 *
 * Find these values in the Firebase Console:
 *   Project Settings -> General -> Your apps -> Web app -> SDK setup.
 */

// Used by app.js (and auth.js) to initialize Firebase.
self.PETMONITOR_FIREBASE_CONFIG = {
  apiKey: "YOUR_WEB_API_KEY",
  authDomain: "your-project-id.firebaseapp.com",
  projectId: "your-project-id",
  storageBucket: "your-project-id.firebasestorage.app",
  appId: "YOUR_APP_ID",
};

// Must match [device].id in petmonitor.toml on the Raspberry Pi.
self.PETMONITOR_DEVICE_ID = "petmonitor-01";
