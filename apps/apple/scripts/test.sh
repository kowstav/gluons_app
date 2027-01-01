#!/bin/zsh
# Tests the Apple app against the real API on a throwaway database. Needs Xcode and the repo's .venv (see README).
#
#   apps/apple/scripts/test.sh                      the shared code, then every screen inside the Mac app
#   apps/apple/scripts/test.sh --ui                 also uses the Mac app from outside. macOS asks for permission once.
#   apps/apple/scripts/test.sh --iphone "iPhone 17" the same screens and outside-in tests on a simulator. An iPad works too.
#   apps/apple/scripts/test.sh --pictures           the App Store pictures instead of the tests, into apps/apple/store/screenshots/.
#                                                   Add --iphone with an iPhone 17 Pro Max or an iPad Pro 13-inch for those sizes.
#
# Results stay in apps/apple/build/, which git ignores. GLUONS_TEST_PORT moves the three ports it uses (default 8865 to 8867).
set -eu
# zsh skips the EXIT trap when -e ends the script inside a function, so every step below that can fail says "|| exit" itself.
apple=${0:A:h:h} root=${0:A:h:h:h:h} ui= phone= pictures=
while (( $# )); do
  case $1 in
    --ui) ui=1 ;;
    --pictures) pictures=1 ;;
    --iphone) phone=${2:?name a simulator, for example \"iPhone 17\"}; shift ;;
    *) sed -n '2,10p' $0; exit 2 ;;
  esac
  shift
done
python=$root/.venv/bin/python
[[ -x $python ]] || { echo "Create .venv first: see Verify in README.md." >&2; exit 1; }

port=${GLUONS_TEST_PORT:-8865} build=$apple/build
mkdir -p $build
for taken in $port $((port + 1)) $((port + 2)); do
  # Another server here would answer in place of the one below, with older code.
  if nc -z 127.0.0.1 $taken 2>/dev/null; then echo "Port $taken is in use. Stop that program or set GLUONS_TEST_PORT." >&2; exit 1; fi
done
server= data=
stop() { [[ -z $server ]] || { kill $server 2>/dev/null || true; wait $server 2>/dev/null || true; rm -rf $data; }; server=; }
trap stop EXIT
trap 'exit 130' INT TERM
# The demo business is one business. Once a test has settled its price, the next one needs a new server to find it waiting.
serve() {
  stop
  data=$(mktemp -d)
  $python $apple/scripts/test_server.py --demo --port $port --control $((port + 1)) --erp $((port + 2)) --data $data >> $build/server.log 2>&1 &
  server=$!
  for _ in {1..120}; do
    curl -sf http://localhost:$port/v1/demo > /dev/null && return
    kill -0 $server 2>/dev/null || break
    sleep 1
  done
  echo "The test server never answered:" >&2; tail -5 $build/server.log >&2; return 1
}
: > $build/server.log
serve || exit 1
export GLUONS_TEST_API=http://localhost:$port GLUONS_TEST_CONTROL=http://127.0.0.1:$((port + 1))
# xcodebuild hands these to the tests without the prefix.
export TEST_RUNNER_GLUONS_TEST_API=$GLUONS_TEST_API TEST_RUNNER_GLUONS_TEST_CONTROL=$GLUONS_TEST_CONTROL

run() {
  local name=$1; shift
  echo "== $name"
  rm -rf $build/$name.xcresult
  if xcodebuild test -project $apple/Gluons.xcodeproj -scheme Gluons -derivedDataPath $build/derived \
      -resultBundlePath $build/$name.xcresult $@ > $build/$name.log 2>&1; then
    grep -E '^(✔|􁁛) Test run|Executed [0-9]+ test' $build/$name.log | tail -2
  else
    grep -E '✘|error: |\*\* TEST' $build/$name.log | grep -v 'com.apple.linkd' | sort -u | tail -40
    echo "The whole log is $build/$name.log"
    return 1
  fi
}

mac="platform=macOS,arch=$(uname -m)"
if [[ -n $pictures ]]; then
  export TEST_RUNNER_GLUONS_STORE_PICTURES=1
  if [[ -n $phone ]]; then where="platform=iOS Simulator,name=$phone" kind=${${${(L)phone}%% *}//[^a-z]/}; else where=$mac kind=mac; fi
  run pictures-$kind -destination $where "-only-testing:GluonsTests/AppTests/picturesForTheStore()" || exit 1
  $python $apple/scripts/store_pictures.py $build/pictures-$kind.xcresult $apple/store/screenshots/$kind $kind || exit 1
  exit
fi

failed=0
if [[ -n $phone ]]; then
  # One at a time, so a failure in one still leaves the result of the other.
  run iphone-app -destination "platform=iOS Simulator,name=$phone" -only-testing:GluonsTests || failed=1
  serve || exit 1
  run iphone-outside -destination "platform=iOS Simulator,name=$phone" -only-testing:GluonsUITests || failed=1
else
  echo "== shared code"
  (cd $apple/GluonsKit && swift test --quiet) || failed=1
  run mac-app -destination $mac -only-testing:GluonsTests || failed=1
  if [[ -n $ui ]]; then serve || exit 1; run mac-outside -destination $mac -only-testing:GluonsUITests || failed=1; fi
fi
exit $failed
