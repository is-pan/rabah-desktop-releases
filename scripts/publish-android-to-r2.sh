#!/usr/bin/env bash
set -euo pipefail

: "${GITHUB_REPOSITORY:?}"
: "${R2_ACCOUNT_ID:?}"
: "${R2_ACCESS_KEY_ID:?}"
: "${R2_SECRET_ACCESS_KEY:?}"
: "${ANDROID_RELEASE_TAG:?}"
: "${ANDROID_ASSET_NAME:?}"
: "${ANDROID_SHA256:?}"
: "${ANDROID_SIZE_BYTES:?}"
: "${ANDROID_APKSIGNER:?Path to Android SDK apksigner}"
: "${ANDROID_AAPT:?Path to Android SDK aapt}"
: "${ANDROID_CHANNEL:?}"

case "$ANDROID_CHANNEL" in
  legacy_update)
    signer_sha256='beea4fd533a6a32b166ba8d016d65d175c3fea6689e3fa96df156bac0b7ba71d'
    manifest_key='android/latest.json'
    ;;
  website)
    signer_sha256='fac61745dc0903786fb9ede62a962b399f7348f0bb6f899b8332667591033b9c'
    manifest_key='android/website/latest.json'
    ;;
  *)
    printf 'Unknown Android release channel.\n' >&2
    exit 1
    ;;
esac

if [[ ! "$ANDROID_RELEASE_TAG" =~ ^android-v[0-9]+\.[0-9]+\.[0-9]+(-[A-Za-z0-9.-]+)?$ ]] ||
   [[ ! "$ANDROID_ASSET_NAME" =~ ^Rabah-Android-[A-Za-z0-9.-]+\.apk$ ]] ||
   [[ ! "$ANDROID_SHA256" =~ ^[a-f0-9]{64}$ ]] ||
   [[ ! "$ANDROID_SIZE_BYTES" =~ ^[1-9][0-9]{0,9}$ ]] ||
   (( ANDROID_SIZE_BYTES > 1073741824 )); then
  printf 'Invalid Android release inputs.\n' >&2
  exit 1
fi

export AWS_ACCESS_KEY_ID="$R2_ACCESS_KEY_ID"
export AWS_SECRET_ACCESS_KEY="$R2_SECRET_ACCESS_KEY"
export AWS_DEFAULT_REGION=auto
export AWS_REGION=auto
export AWS_EC2_METADATA_DISABLED=true
endpoint="https://${R2_ACCOUNT_ID}.r2.cloudflarestorage.com"
bucket="rabah-desktop-downloads"
work_dir="$(mktemp -d "${RUNNER_TEMP:-/tmp}/rabah-android-publish.XXXXXX")"

gh release download "$ANDROID_RELEASE_TAG" --repo "$GITHUB_REPOSITORY" \
  --pattern "$ANDROID_ASSET_NAME" --dir "$work_dir"
apk="$work_dir/$ANDROID_ASSET_NAME"

"$ANDROID_APKSIGNER" verify --verbose --print-certs "$apk" > "$work_dir/signature.txt"
if ! awk -v expected="$signer_sha256" '
  $0 == "Signer #1 certificate SHA-256 digest: " expected { found=1 }
  $0 == "Number of signers: 1" { single=1 }
  END { exit !(found && single) }
' "$work_dir/signature.txt"; then
  printf 'Unexpected Android signing certificate.\n' >&2
  exit 1
fi
"$ANDROID_AAPT" dump badging "$apk" > "$work_dir/badging.txt"
gh api "repos/${GITHUB_REPOSITORY}/releases/tags/${ANDROID_RELEASE_TAG}" > "$work_dir/release.json"

verify_file() {
  local file="$1"
  [[ "$(stat -c '%s' "$file")" == "$ANDROID_SIZE_BYTES" ]] &&
    [[ "$(sha256sum "$file" | awk '{print $1}')" == "$ANDROID_SHA256" ]]
}

if ! verify_file "$apk"; then
  printf 'APK does not match the original size and SHA-256.\n' >&2
  exit 1
fi
unzip -tqq "$apk"
unzip -Z1 "$apk" | awk '$0 == "AndroidManifest.xml" { found=1 } END { exit !found }'

upload_and_verify() {
  local key="$1" cache_control="$2"
  aws s3 cp "$apk" "s3://${bucket}/${key}" --endpoint-url "$endpoint" \
    --only-show-errors --content-type application/vnd.android.package-archive \
    --cache-control "$cache_control" \
    --content-disposition "attachment; filename=\"${ANDROID_ASSET_NAME}\""
  aws s3 cp "s3://${bucket}/${key}" "$work_dir/readback.apk" \
    --endpoint-url "$endpoint" --only-show-errors
  if ! verify_file "$work_dir/readback.apk"; then
    printf 'R2 readback failed: %s\n' "$key" >&2
    exit 1
  fi
}

# Generate metadata from the actual signed APK. Refuse stale or same-code/different-byte releases.
aws s3api list-objects-v2 --bucket "$bucket" --prefix "$manifest_key" \
  --endpoint-url "$endpoint" --output json > "$work_dir/manifest-existing.json"
if jq -e --arg key "$manifest_key" 'any(.Contents[]?; .Key == $key)' "$work_dir/manifest-existing.json" >/dev/null; then
  aws s3 cp "s3://${bucket}/${manifest_key}" "$work_dir/previous.json" --endpoint-url "$endpoint" --only-show-errors
fi
python3 scripts/android-update-manifest.py \
  --badging "$work_dir/badging.txt" --release "$work_dir/release.json" \
  --channel "$ANDROID_CHANNEL" \
  --tag "$ANDROID_RELEASE_TAG" --asset "$ANDROID_ASSET_NAME" \
  --sha256 "$ANDROID_SHA256" --size "$ANDROID_SIZE_BYTES" \
  --previous "$work_dir/previous.json" --output "$work_dir/latest.json"

version_key="android/${ANDROID_RELEASE_TAG}/${ANDROID_ASSET_NAME}"
# Never replace different bytes at an immutable version URL.
aws s3api list-objects-v2 --bucket "$bucket" --prefix "$version_key" \
  --endpoint-url "$endpoint" --output json > "$work_dir/existing.json"
if jq -e --arg key "$version_key" 'any(.Contents[]?; .Key == $key)' "$work_dir/existing.json" >/dev/null; then
  aws s3 cp "s3://${bucket}/${version_key}" "$work_dir/readback.apk" \
    --endpoint-url "$endpoint" --only-show-errors
  if ! verify_file "$work_dir/readback.apk"; then
    printf 'Immutable version URL already contains a different APK.\n' >&2
    exit 1
  fi
else
  upload_and_verify "$version_key" 'public, max-age=31536000, immutable'
fi
# The old updater and the website serve different Android package names.
if [[ "$ANDROID_CHANNEL" == "website" ]]; then
  upload_and_verify 'latest/Rabah-Android.apk' 'public, max-age=60, must-revalidate'
fi
aws s3 cp "$work_dir/latest.json" "s3://${bucket}/${manifest_key}" --endpoint-url "$endpoint" \
  --only-show-errors --content-type 'application/json; charset=utf-8' \
  --cache-control 'no-cache, no-store, must-revalidate'
aws s3 cp "s3://${bucket}/${manifest_key}" "$work_dir/latest-readback.json" --endpoint-url "$endpoint" --only-show-errors
cmp "$work_dir/latest.json" "$work_dir/latest-readback.json"

printf 'Published and verified:\nhttps://download.rabah.ai/%s\nhttps://download.rabah.ai/%s\n' "$version_key" "$manifest_key"
if [[ "$ANDROID_CHANNEL" == "website" ]]; then
  printf '%s\n' 'https://download.rabah.ai/latest/Rabah-Android.apk'
fi
