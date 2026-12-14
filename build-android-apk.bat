@echo off
echo ====================================================================
echo   Enterprise Biometric Attendance ^& Payroll - Android APK Builder
echo ====================================================================
echo.

where node >nul 2>nul
if %ERRORLEVEL% NEQ 0 (
  echo [ERROR] Node.js is not installed. Download Node.js LTS first, or use Method 1 in ANDROID_APK_DELIVERY_GUIDE.md ^(PWABuilder 2-Minute Cloud APK^).
  pause
  exit /b 1
)

echo [1/4] Installing Capacitor Android packages...
call npm install

if not exist "android" (
  echo [2/4] Initializing Native Android project...
  call npx cap add android
)

echo [3/4] Injecting Camera ^& Biometric Permissions into AndroidManifest.xml...
node inject-permissions.js

echo [4/4] Syncing web assets into Android project...
call npx cap sync android

if exist "android\gradlew.bat" (
  echo Attempting direct debug APK build via Gradle...
  cd android
  call gradlew.bat assembleDebug
  cd ..
  if exist "android\app\build\outputs\apk\debug\app-debug.apk" (
    copy /Y "android\app\build\outputs\apk\debug\app-debug.apk" ".\Staff_Biometric_Payroll_App.apk" >nul
    echo.
    echo [SUCCESS] APK Ready: Staff_Biometric_Payroll_App.apk
    pause
    exit /b 0
  )
)

echo Opening project in Android Studio ^(Build -^> Build Bundle^(s^) / APK^(s^) -^> Build APK^)...
call npx cap open android
pause
