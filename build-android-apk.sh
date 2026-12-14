#!/usr/bin/env bash
set -e
echo "===================================================================="
echo "  Enterprise Biometric Attendance & Payroll - Android APK Builder"
echo "===================================================================="

npm install
if [ ! -d "android" ]; then
  npx cap add android
fi
node inject-permissions.js
npx cap sync android

if [ -f "android/gradlew" ]; then
  (cd android && ./gradlew assembleDebug) && cp android/app/build/outputs/apk/debug/app-debug.apk ./Staff_Biometric_Payroll_App.apk || npx cap open android
fi
echo "Done! Check Staff_Biometric_Payroll_App.apk or build via Android Studio."
