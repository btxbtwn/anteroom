#!/bin/bash
# Exercise the local Xcode command without starting a simulator.
set -euo pipefail
cd "$(dirname "$0")/.."
export ANTEROOM_TEST_DESTINATION='platform=iOS Simulator,name=iPad Pro'
export ANTEROOM_TEST_ONLY='AnteroomUITests/IPadSandboxTests'
export ANTEROOM_TEST_RESULTS='/tmp/result bundle.xcresult'
sysctl() { [[ "$*" == "-n hw.memsize" && -n "$memory" ]] && echo "$memory"; }
xcodebuild() {
  [[ "$1" == test ]] || exit 1
  shift
  if [[ "$serial" == yes ]]; then
    [[ "$1 $2 $3 $4" == "-jobs 1 -parallel-testing-enabled NO" ]] || exit 1
    shift 4
  fi
  [[ "$#" == 10 && "$1" == -project && "$2" == Anteroom.xcodeproj &&
     "$3" == -scheme && "$4" == Anteroom && "$5" == "-only-testing:$ANTEROOM_TEST_ONLY" &&
     "$6" == -destination && "$7" == "$ANTEROOM_TEST_DESTINATION" &&
     "$8" == -resultBundlePath && "$9" == "$ANTEROOM_TEST_RESULTS" && "${10}" == CODE_SIGNING_ALLOWED=NO ]]
}
check_build() (
  memory=$1 serial=$2 ANTEROOM_XCODE_DEFAULTS=$3
  source ./sandbox-xcodebuild.sh
)
check_build 8589934592 yes 0
check_build 4294967296 yes 0
check_build 17179869184 no 0
check_build '' no 0
check_build 8589934592 no 1
