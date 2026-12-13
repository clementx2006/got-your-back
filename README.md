# Got Your Back (GYB) · clementx2006 fork

GYB backs up Gmail messages to local storage through the Gmail API over HTTPS.
[clementx2006/got-your-back](https://github.com/clementx2006/got-your-back)
is an independently maintained fork of
[GAM-team/got-your-back](https://github.com/GAM-team/got-your-back),
originally written by [Jay Lee](mailto:jay0lee@gmail.com).
The [Apache License 2.0](LICENSE) and upstream copyright notices remain in place.

This fork builds on upstream **1.97**. The first fork release candidate is
**1.97+cx.1**, with planned tag **v1.97+cx.1**. See the [changelog](CHANGELOG.md)
for the quota and backup fixes, validation history and
[restore limitations](CHANGELOG.md#restore-reconciliation).

## Getting started

Use the [fork releases page](https://github.com/clementx2006/got-your-back/releases)
to check for published builds. Until a build is available, use the local
instructions below. Upstream installers and download links may install a
different version. Keep the executable and its entire `lib/` directory together.

For general setup and usage, see the [upstream wiki](https://github.com/GAM-team/got-your-back/wiki)
and [original discussion group](https://groups.google.com/group/got-your-back).
Report fork-specific issues to [this repository](https://github.com/clementx2006/got-your-back/issues).
Keep credentials and mailbox contents out of reports.

## Version and update policy

- Append the [PEP 440 local version](https://packaging.python.org/en/latest/specifications/version-specifiers/#local-version-identifiers)
  `+cx.N` to the upstream base. Increment the revision within that base
  (`1.97+cx.2`, `1.97+cx.3`, …). Restart at `+cx.1` on a new base, e.g. `1.98+cx.1`.
  Prefix the application version with `v` for the GitHub tag only.
- Weekly checks select the highest stable fork version among the first 100
  releases returned by the fork API. They ignore drafts, prereleases, plain
  upstream versions and unrelated suffixes. `1.97+cx.10` sorts after `1.97+cx.2`.
  Create `noupdatecheck.txt` in the configuration folder to skip automatic checks.
- The standalone `install-gyb.sh` uses Python 3 and the fork's release assets.
  Its default selection uses the same numeric ordering. An explicit version
  such as `-v 1.97+cx.1` requires a matching published tag and platform archive.
- PyInstaller preserves the display version in Windows string resources and
  encodes major, minor, patch and fork revision as four integers, each at most
  65535. For this build the tuple is `(1, 97, 0, 1)`. Inno Setup reads both
  values from the executable for its [numeric](https://jrsoftware.org/ishelp/topic_setup_versioninfoversion.htm)
  and [textual](https://jrsoftware.org/ishelp/topic_setup_versioninfotextversion.htm)
  metadata. Windows packaging still needs native testing.

## Local macOS ARM64 build

The tested environment was macOS 26.7.3 on Apple Silicon, native CPython 3.15.3,
OpenSSL 4.1.1 and pip 26.3. [The build snapshot](requirements-macos-arm64.txt)
records the installed packages, including these direct dependencies.

| Package | Tested version |
| --- | --- |
| google-api-python-client | 2.204.1 |
| google-auth | 2.63.5 |
| google-auth-httplib2 | 0.4.4 |
| google-auth-oauthlib | 1.5.0 |
| httplib2 | 0.32.1 |
| packaging | 26.4 |
| PyInstaller | 6.22.3 |
| pyinstaller-hooks-contrib | 2026.11 |

The multipart recovery path is enabled only with `google-api-python-client==2.204.1`.
Other client versions use individual requests with the same quota limiter.

From the repository root, use an ARM64 Python and the macOS command line tools.
For a fresh environment, run the following setup once.

```sh
python3.15 -m venv .venv
.venv/bin/python -m pip install -r requirements-macos-arm64.txt
```

Run the remaining blocks in the same shell. Build into a fresh staging folder
so the archive contains only the application, bundled dependencies and release
documentation. The following tests and smoke checks work offline.
The separate `--version` diagnostic attempts a live TLS connection to Google.

```sh
set -e
.venv/bin/python -m pip check
.venv/bin/python -m unittest discover -v
mkdir -p dist
out=$(mktemp -d dist/gyb-release.XXXXXXXX)
unset codesign_identity
export PYINSTALLER_CONFIG_DIR="$PWD/$out/cache" PYINSTALLER_BUILD_ONEDIR=yes
.venv/bin/python -m PyInstaller --clean --distpath "$out/stage" --workpath "$out/build" gyb.spec
app="$out/stage/gyb"
file "$app/gyb"
test "$(lipo -archs "$app/gyb")" = arm64
codesign --verify --strict "$app/gyb"
"$app/gyb" --help >/dev/null
version=$("$app/gyb" --short-version)
test "$version" = "1.97+cx.1"
test "$version" = "$(.venv/bin/python gyb.py --short-version)"
```

This is an ad hoc signed, one-directory build. Local signature verification
does not establish Developer ID signing, notarisation or Gatekeeper acceptance
on another Mac.

## Archive and SHA-256

Use the existing `macos-aarch64` asset naming convention. Preserve the top-level
`gyb/` directory. Create and check the checksum in the archive's directory so it
can be verified again after moving both files.

```sh
cp LICENSE README.md CHANGELOG.md requirements-macos-arm64.txt requirements.txt "$app/"
archive="gyb-$version-macos-aarch64.tar.xz"
COPYFILE_DISABLE=1 tar -cJf "$out/$archive" -C "$out/stage" gyb
(
  cd "$out"
  shasum -a 256 "$archive" > "$archive.sha256"
  shasum -a 256 -c "$archive.sha256"
  mkdir verify
  tar -xJf "$archive" -C verify
  cd verify
  test "$(./gyb/gyb --short-version)" = "$version"
  ./gyb/gyb --help >/dev/null
  codesign --verify --strict ./gyb/gyb
)
echo "$out/$archive"
```

## GitHub Actions review

These recommendations apply to the inherited workflows. They have not been applied.

- In [build.yml](.github/workflows/build.yml), start with a read-only, offline
  test job for pull requests and pushes. Pin actions to reviewed commits,
  replace `actions/checkout@master` and the upstream custom Python setup with
  pinned tooling, and review the external Windows ARM64 wheels before use.
  Run the full unit suite and smoke-test `--short-version` and `--help`.
  Keep the GAM-team live API job and credential decryption out of fork builds.
- Build ARM64 macOS artifacts with the local recipe. Skip certificate import,
  the Jay Lee identity and Apple notarisation. For Windows, skip Certum setup,
  signing, verification and teardown. Start with ZIPs. An unsigned Inno Setup
  path would also need conditional `SignTool` and `SignedUninstaller` directives.
  Test each additional platform independently before distributing binaries.
- Include the license, changelog and checksums with artifacts. Restrict
  attestation and identity permissions to trusted jobs. Separate publication
  from builds. The inherited publish job runs on pushes and manual dispatch,
  sends files to VirusTotal and creates a date-tagged draft. Replace it with
  an explicitly authorised release job that checks the tag against
  `v` plus the built version. Keep external scanning separately opt-in.
- [get-cacerts.yaml](.github/workflows/get-cacerts.yaml) schedules direct
  commits and pushes. Prefer a reviewed bundle diff with download and
  certificate validation before updating the trusted roots.
