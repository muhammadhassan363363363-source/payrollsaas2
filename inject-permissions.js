const fs = require('fs');
const path = require('path');

const manifestPath = path.join(__dirname, 'android', 'app', 'src', 'main', 'AndroidManifest.xml');
if (!fs.existsSync(manifestPath)) {
  console.log('AndroidManifest.xml not found yet; run npx cap add android first.');
  process.exit(0);
}

let xml = fs.readFileSync(manifestPath, 'utf8');
const perms = [
  '<uses-permission android:name="android.permission.CAMERA" />',
  '<uses-permission android:name="android.permission.USE_BIOMETRIC" />',
  '<uses-permission android:name="android.permission.USE_FINGERPRINT" />',
  '<uses-feature android:name="android.hardware.camera" android:required="false" />',
  '<uses-feature android:name="android.hardware.camera.front" android:required="false" />'
];

for (const p of perms) {
  const key = p.split('"')[1];
  if (!xml.includes(key)) {
    xml = xml.replace('</manifest>', `    ${p}\n</manifest>`);
  }
}

fs.writeFileSync(manifestPath, xml, 'utf8');
console.log('Injected Camera & Biometric permissions into AndroidManifest.xml');

// Copy custom app launcher icons into android/app/src/main/res
const srcResDir = path.join(__dirname, 'assets', 'android-res');
const dstResDir = path.join(__dirname, 'android', 'app', 'src', 'main', 'res');
function copyRecursive(src, dst) {
  if (!fs.existsSync(src)) return;
  fs.mkdirSync(dst, { recursive: true });
  for (const entry of fs.readdirSync(src, { withFileTypes: true })) {
    const s = path.join(src, entry.name);
    const d = path.join(dst, entry.name);
    if (entry.isDirectory()) {
      copyRecursive(s, d);
    } else {
      fs.copyFileSync(s, d);
    }
  }
}
if (fs.existsSync(srcResDir) && fs.existsSync(dstResDir)) {
  copyRecursive(srcResDir, dstResDir);
  console.log('Applied custom Android launcher icons to android/app/src/main/res');
}
