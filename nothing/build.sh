#!/usr/bin/env bash
# Compile the selected NothingOSS GKI tree with its declared Android Clang.
set -euo pipefail

cd "$GITHUB_WORKSPACE"
mkdir -p build-logs

kernel="$KERNEL_ROOT/common"
toolchain="$GITHUB_WORKSPACE/nothing-clang"
clang_version="$(python3 -c 'import json; print(json.load(open("nothing-plan.json"))["clang_version"])')"
[[ "$clang_version" =~ ^r[0-9]+[a-z0-9]*$ ]]

install_toolchain() (
  clang_ref="$(python3 -c 'import json, nothing; from pathlib import Path; p=json.load(open("nothing-plan.json")); refs=json.loads(Path(nothing.__file__).with_name("toolchains.json").read_text()); print(refs.get(p["clang_version"], "refs/heads/" + p["android_version"] + "-release"))')"
  clang_repository=https://android.googlesource.com/platform/prebuilts/clang/host/linux-x86
  clang_sha="$(git ls-remote --exit-code "$clang_repository" "$clang_ref" | cut -f1)"
  [[ "$clang_sha" =~ ^[0-9a-f]{40}$ ]]
  staging=$(mktemp -d "$GITHUB_WORKSPACE/.nothing-clang.XXXXXX")
  trap 'rm -rf -- "$staging"' EXIT
  clang_dir="clang-$clang_version"
  mkdir "$staging/unpacked"
  if curl -fsSL --retry 2 --retry-all-errors --connect-timeout 30 --max-time 180 \
    "$clang_repository/+archive/$clang_sha/$clang_dir.tar.gz" -o "$staging/clang.tar.gz" \
    && tar -xzf "$staging/clang.tar.gz" -C "$staging/unpacked"; then
    compiler="$staging/unpacked"
  else
    echo "Clang archive download or extraction failed. Fetching $clang_dir from AOSP Git at $clang_sha."
    checkout="$staging/repo"
    git init -q "$checkout"
    git -C "$checkout" remote add origin "$clang_repository"
    git -C "$checkout" config remote.origin.promisor true
    git -C "$checkout" config remote.origin.partialclonefilter blob:none
    git -C "$checkout" sparse-checkout set --cone "$clang_dir"
    git -C "$checkout" fetch --depth=1 --filter=blob:none --no-tags origin "$clang_sha"
    git -C "$checkout" checkout --detach "$clang_sha"
    compiler="$checkout/$clang_dir"
  fi
  "$compiler/bin/clang" --version
  printf '%s\n' "$clang_repository@$clang_sha/$clang_dir" > "$compiler/nothing-source.txt"
  rm -rf -- "$toolchain"
  mv -- "$compiler" "$toolchain"
)

if [[ ! -x "$toolchain/bin/clang" || ! -s "$toolchain/nothing-source.txt" ]]; then
  install_toolchain
fi
export PATH="$toolchain/bin:$PATH"
clang --version
export KCFLAGS="${KCFLAGS:-} -D__ANDROID_COMMON_KERNEL__"
export KBUILD_BUILD_USER=NothingBuilder
export KBUILD_BUILD_HOST=github-actions
export KBUILD_BUILD_VERSION=1
custom_time="$(python3 -c 'import json; print(json.load(open("nothing-plan.json")).get("build_settings", {}).get("build_time", ""))')"
export KBUILD_BUILD_TIMESTAMP="${custom_time:-$(date -u '+%a %b %d %T UTC %Y')}"
echo "Build timestamp: $KBUILD_BUILD_TIMESTAMP"
out="$KERNEL_ROOT/out"
collect_config() {
  local status=$?
  if [[ -f "$out/.config" ]]; then cp "$out/.config" build-logs/kernel.config; fi
  if [[ -f "$out/include/config/auto.conf" ]]; then
    cp "$out/include/config/auto.conf" build-logs/kernel.auto.conf
  fi
  if [[ -f "$out/include/config/kernel.release" ]]; then
    cp "$out/include/config/kernel.release" build-logs/kernel.release
  fi
  exit "$status"
}
trap collect_config EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
branch="$(python3 -c 'import json; p=json.load(open("nothing-plan.json")); print(p["android_version"] + "-" + p["kernel_version"])')"
kmi="$(python3 -c 'import json; print(json.load(open("nothing-plan.json"))["kmi_generation"])')"
[[ "$branch" =~ ^android[0-9]+-[0-9]+\.[0-9]+$ && "$kmi" =~ ^[0-9]+$ ]]

# Defconfig already contains the inherited upstream patch options. Preserve the
# Nothing KMI identity; the generic workflow's naming step is skipped.
make_args=(-C "$kernel" O="$out" ARCH=arm64 LLVM=1 LLVM_IAS=1 \
  CROSS_COMPILE=aarch64-linux-gnu- CROSS_COMPILE_COMPAT=arm-linux-gnueabi- \
  BRANCH="$branch" KMI_GENERATION="$kmi" EXTRAVERSION=)
make "${make_args[@]}" gki_defconfig
local_suffix="$(python3 -m nothing.versioning prepare --kernel "$kernel" --out "$out")"
python3 -m nothing.compile_config prepare --kernel "$kernel" --out "$out"
make_args+=(LOCALVERSION="$local_suffix")
make "${make_args[@]}" olddefconfig
# olddefconfig leaves an existing auto.conf unchanged, and kernelrelease skips
# the normal build's automatic sync. Refresh the file setlocalversion reads.
make "${make_args[@]}" syncconfig
python3 -m nothing.versioning config --out "$out"
python3 -m nothing.compile_config check --out "$out"
# Query the kernel itself before starting parallel compilation. The name limit
# applies to the full release, including source config and Android KMI suffixes.
planned_release="$(make "${make_args[@]}" --no-print-directory -s kernelrelease | tail -n 1)"
printf '%s\n' "$planned_release" > build-logs/kernel.release
python3 -m nothing.versioning check --release "$planned_release"
python3 -m nothing.verify config --kernel "$kernel" --out "$out"
make "${make_args[@]}" -j"$(nproc)" Image
test -s "$out/arch/arm64/boot/Image"
python3 -m nothing.verify record --kernel "$kernel" --out "$out" --clang "$toolchain/bin/clang"
