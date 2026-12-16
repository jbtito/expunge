# Release checklist for 1.0.0-rc1

## Test locally

Run these from the extracted expunge directory as your normal user. Tests create temporary synthetic images. No personal photos are required.

```sh
sudo apt install python3-tk python3-pil libimage-exiftool-perl libjpeg-turbo-progs xdg-utils xvfb xauth dpkg desktop-file-utils
xvfb-run -a /usr/bin/python3 -m unittest discover -s tests -v
./build.sh
dpkg-deb --info dist/*.deb
```

Expect 18 passing tests with no skips. Install on a disposable Kali VM, launch via the menu and try each save flow on test photos. Confirm the saved path, compare the original and exported tags, check orientation and test uninstall. Check the maintainer name, GitHub noreply address in packaging/control, licence credit and icon rights before publishing. Rebuild if you change anything.

## First private repository

These optional commands assume Git, GitHub CLI, SSH and GPG are already configured on your computer. Keep signing keys local. Review the staged files before committing.

```sh
git init -b main
git add .github/workflows/test.yml .gitignore LICENSE README.md RELEASING.md build.sh expunge.py packaging/control packaging/exPunge.desktop tests/test_editor.py
git diff --cached --stat
git commit -S -m "Prepare exPunge Privacy Edition 1.0.0-rc1"
gh repo create expunge --private --source=. --remote=origin --push
```

Wait for the Test and package workflow to pass. It runs on Ubuntu. Test separately on Kali.

## Sign and prepare a draft

Start with a clean working tree. Only run this after checking the commit. GitHub will receive a tag and a draft release.

```sh
git tag -s v1.0.0-rc1 -m "exPunge 1.0.0-rc1"
git push origin v1.0.0-rc1
./build.sh
git archive --prefix=expunge/ --format=tar.gz -o dist/expunge-1.0.0-rc1.tar.gz v1.0.0-rc1
(cd dist && sha256sum expunge_1.0.0~rc1_all.deb expunge-1.0.0-rc1.tar.gz > SHA256SUMS && gpg --armor --detach-sign SHA256SUMS)
gh release create v1.0.0-rc1 --verify-tag --draft --prerelease --title 'exPunge 1.0.0-rc1' --notes 'Test release for Kali and Debian. Read README.md before using.' dist/expunge_1.0.0~rc1_all.deb dist/expunge-1.0.0-rc1.tar.gz dist/SHA256SUMS dist/SHA256SUMS.asc
```

Review the draft, repository visibility and public signing identity before sharing. For a signed release, users can verify with a trusted public key using `gpg --verify SHA256SUMS.asc SHA256SUMS`, then run `sha256sum -c SHA256SUMS` alongside both files. Checksums alone cannot authenticate the publisher.
