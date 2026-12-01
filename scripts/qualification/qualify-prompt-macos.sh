#!/usr/bin/env bash
set -euo pipefail
role=$1
input=scripts/qualification/prompt-suite-inputs.json
mkdir -p build/proof
candidate_name=$(jq -er .prompt.archive "$input")
candidate=$(find "$PWD/build/prompt" -type f -name "$candidate_name")
candidate_sha=$(jq -er .prompt.archiveSha256 "$input")
printf '%s  %s\n' "$candidate_sha" "$candidate" | shasum -a 256 -c
entry=$(tar -tzf "$candidate" | awk '/\/artifacts\/release-manifest\.json$/')
tar -xOf "$candidate" "$entry" > build/manifest.json
printf '%s  %s\n' "$(jq -er .prompt.manifestSha256 "$input")" build/manifest.json | shasum -a 256 -c
asset=$(jq -er --arg role "$role" '.suite[$role].asset' "$input")
work=$(mktemp -d /tmp/pmt-XXXXXXXX)
work=$(cd "$work" && pwd -P)
package="$work/$asset"
curl -fLsS --retry 3 --max-time 600 -o "$package" "https://github.com/Aixand/aixand-suite/releases/download/suite/v0.1.0-alpha.7/$asset"
printf '%s  %s\n' "$(jq -er --arg role "$role" '.suite[$role].sha256' "$input")" "$package" | shasum -a 256 -c
if [[ "$role" == server ]]; then
    chmod +x "$package"
    mkdir "$work/installer-home"
    HOME="$work/installer-home" XDG_CONFIG_HOME="$work/installer-home/config" "$package" install --directory "$work/app" --configure-later --installation-mode isolated --yes
    runtime="$work/app/runtime"
else
    tar -xzf "$package" -C "$work"
    runtime="$work/Aixand.app/Contents/Resources/runtime"
fi
test "$(jq -er .build "$runtime/manifest.json")" = "$(jq -er --arg role "$role" '.suite[$role].build' "$input")"
test "$(jq -er .version "$runtime/manifest.json")" = 0.1.0-alpha.7
"$runtime/node/bin/node" suite-harness/scripts/runtime/qualify-prompt-alpha7.mjs --product prompt-manager --native-feed "$2" \
  --runtime "$runtime" --old-artifact "$runtime/products/artifacts/prompt-manager" \
  --new-archive "$candidate" --new-sha256 "$candidate_sha" --new-manifest "$PWD/build/manifest.json" \
  --work "$work/case" --report "$PWD/build/proof/qualification.json" 2>&1 | tee build/proof/qualification.log
