# Android `.APK` Build & Client Delivery Guide (v3.2 — 100% Offline Ready)

This package contains everything needed to compile and deliver the **Staff AI Face Attendance & 1-Click Payroll** Android App (`.apk`) plus its **SQLite Cloud Sync & Disbursement Backend**.

### What's New in v3.2
- **100% Offline First-Launch Ready:** Tailwind CSS, Lucide Icons, `face-api.js`, and all 128-D AI Face neural models are bundled locally inside `www/vendor/` and `www/models/` — no internet is required even on the very first launch.
- **Face-Only Staff Attendance (IN / OUT):** Worker fingerprint bypass has been completely removed. Hardware device fingerprint is reserved strictly for **Owner/Admin Kiosk Unlock** and **Salary Transfer Authorization**.
- **Hashed Admin PIN (SHA-256):** Admin PIN is stored as a SHA-256 hash instead of plain text (default PIN: `1234`).
- **Conflict-Safe Cloud Sync:** Supports both `https://` and local office `http://` servers with timestamp conflict protection (`HTTP 409`) so two devices cannot accidentally overwrite each other.

---

## Method 1 — Fastest `.APK` in 2 Minutes (No Android Studio Required)
1. Upload the `www/` folder (`index.html`, `manifest.json`, `sw.js`, `icons/`, `vendor/`, and `models/`) to **Netlify Drop** (`app.netlify.com/drop`) or **Cloudflare Pages**.
2. Copy your live `https://...` link and paste it into **PWABuilder.com**.
3. Click **Package for Stores → Android → Download Package** to get a signed `.apk`.

---

## Method 2 — Native Capacitor Android `.APK` (Recommended for 100% Offline Use)
1. Install **Node.js LTS** and **Android Studio** on your Windows/Mac PC.
2. Double-click **`build-android-apk.bat`** (Windows) or run **`./build-android-apk.sh`** (Mac/Linux).
3. The script installs Capacitor, injects `CAMERA`, `USE_BIOMETRIC`, and `USE_FINGERPRINT` permissions into `AndroidManifest.xml`, bundles all local offline files, and builds `Staff_Biometric_Payroll_App.apk`.

---

## Optional Cloud SQLite Database & Live Banking/SMS Backend (`backend/`)
1. Copy `backend/.env.example` to `backend/.env` and set a strong `API_SYNC_SECRET`.
2. Run locally or deploy on Render / Railway / VPS:
   ```bash
   pip install -r backend/requirements.txt
   uvicorn server:app --app-dir backend --host 0.0.0.0 --port 8000
   ```
3. Paste your backend URL and `API_SYNC_SECRET` into **Settings & Sync** inside the app.
