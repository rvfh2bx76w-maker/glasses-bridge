#!/bin/sh
# Installs, runs the tests, and keeps the screenshots (connectedCheck would uninstall them).
set -x
gradle -p android assembleDebug assembleDebugAndroidTest || exit 1
adb install -r -g android/app/build/outputs/apk/debug/app-debug.apk || exit 1
adb install -r -g android/app/build/outputs/apk/androidTest/debug/app-debug-androidTest.apk || exit 1
python3 android/test_server.py > conductor.log 2>&1 &
server=$!
adb shell am instrument -w io.local.glassesbridge.test/androidx.test.runner.AndroidJUnitRunner | tee instrument.txt
adb pull /sdcard/Android/data/io.local.glassesbridge/files/shots shots
adb logcat -d > logcat.txt
kill "$server"
grep -q "^OK (" instrument.txt
