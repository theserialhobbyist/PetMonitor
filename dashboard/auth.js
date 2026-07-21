/**
 * PetMonitor dashboard authentication gate.
 *
 * Initializes Firebase and requires Email/Password sign-in before the
 * dashboard is shown or any Firestore queries run. Enable the
 * Email/Password provider in the Firebase Console and create user
 * accounts there (Authentication -> Users -> Add user).
 *
 * Loads before app.js. app.js waits on window.petmonitorReady, which
 * resolves once a user is authenticated.
 */

// Initialize Firebase once, here, so app.js reuses the same app instance.
// Guard against double-init (e.g. a stale cached script) which otherwise
// throws app/duplicate-app and breaks the dashboard.
if (!firebase.apps.length) {
  firebase.initializeApp(self.PETMONITOR_FIREBASE_CONFIG);
}

const auth = firebase.auth();

// app.js awaits this promise before touching Firestore.
let _resolveReady;
window.petmonitorReady = new Promise((resolve) => {
  _resolveReady = resolve;
});

const loginOverlay = document.getElementById("login-overlay");
const loginForm = document.getElementById("login-form");
const loginError = document.getElementById("login-error");
const appMain = document.getElementById("app-main");
const signoutBtn = document.getElementById("signout-btn");

let _readySignalled = false;

auth.onAuthStateChanged((user) => {
  if (user) {
    loginOverlay.hidden = true;
    appMain.hidden = false;
    signoutBtn.hidden = false;
    // Signal app.js exactly once (first successful sign-in this load).
    if (!_readySignalled) {
      _readySignalled = true;
      _resolveReady(user);
    }
  } else {
    loginOverlay.hidden = false;
    appMain.hidden = true;
    signoutBtn.hidden = true;
  }
});

loginForm.addEventListener("submit", (e) => {
  e.preventDefault();
  loginError.hidden = true;
  const email = document.getElementById("login-email").value.trim();
  const password = document.getElementById("login-password").value;

  auth.signInWithEmailAndPassword(email, password).catch((err) => {
    loginError.textContent = friendlyError(err);
    loginError.hidden = false;
  });
});

signoutBtn.addEventListener("click", () => {
  auth.signOut();
  // Reload so app.js state (listeners, charts) is fully reset on next login.
  window.location.reload();
});

function friendlyError(err) {
  switch (err.code) {
    case "auth/invalid-email":
      return "That email address is not valid.";
    case "auth/user-disabled":
      return "This account has been disabled.";
    case "auth/user-not-found":
    case "auth/wrong-password":
    case "auth/invalid-credential":
      return "Incorrect email or password.";
    case "auth/too-many-requests":
      return "Too many attempts. Try again later.";
    default:
      return "Sign-in failed. " + (err.message || "");
  }
}
