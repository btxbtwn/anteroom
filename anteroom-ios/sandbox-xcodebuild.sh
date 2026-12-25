#!/bin/bash
# Run from test-sandbox.sh. Set ANTEROOM_XCODE_DEFAULTS=1 to leave scheduling to Xcode.
set -euo pipefail
memory=$(sysctl -n hw.memsize 2>/dev/null || true)
set --
if [[ "${ANTEROOM_XCODE_DEFAULTS:-0}" != 1 && "$memory" =~ ^[0-9]+$ ]] &&
   (( memory > 0 && memory <= 8 * 1024 * 1024 * 1024 )); then
  set -- -jobs 1 -parallel-testing-enabled NO
fi

# ANTEROOM_TEST_ONLY narrows the run, e.g. to AnteroomUITests/IPadSandboxTests on an iPad.
xcodebuild test "$@" -project Anteroom.xcodeproj -scheme Anteroom -only-testing:"${ANTEROOM_TEST_ONLY:-AnteroomUITests}" \
  -destination "${ANTEROOM_TEST_DESTINATION:-platform=iOS Simulator,name=iPhone 17}" \
  -resultBundlePath "${ANTEROOM_TEST_RESULTS:-/tmp/anteroom-sandbox-$(date +%s).xcresult}" \
  CODE_SIGNING_ALLOWED=NO
