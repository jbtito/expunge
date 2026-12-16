# exPunge • Metadata Editor

Edit JPEG and PNG tags offline on Linux. The editor uses Tk, ExifTool and jpegtran locally. It does not upload photos. Version 1.0.0-rc1 is a release candidate for testing on Kali and Debian.

![exPunge showing sample camera, date and GPS tags with Wipe Only and Wipe & Replace controls](docs/expunge.png)

## Install the package

From the folder containing the download, run `sudo apt install ./expunge_1.0.0~rc1_all.deb`. APT may need the internet to fetch dependencies. Run `/usr/bin/expunge` or search Applications for exPunge. Remove with `sudo apt remove expunge`.

An earlier user launcher may still open the previous version. Check `grep '^Exec=' ~/.local/share/applications/exPunge.desktop`. If it points to your old exPunge script, move that launcher aside with `mv -n ~/.local/share/applications/exPunge.desktop ~/.local/share/applications/exPunge.desktop.disabled`. Log out and back in if necessary. Reverse the move to restore the old launcher. The package leaves your local script alone.

## Choose how to save

Open a disposable photo first. Check the filename and folder above the form.

* **Wipe Only** writes a separate export beside the original. Look for export-*.jpeg or export-*.png in the save confirmation.
* **Wipe & Replace** starts with a stripped copy. Only enter values you intend to share in the new form. Technical tags can be created automatically.
* **Review edits** changes the selected file after confirmation and keeps a timestamped backup in its folder. Other metadata can remain. Keep backups private. The two format suggestions are random on opening. Clear both to keep the existing settings.
* **View all tags** displays ExifTool's saved values. Check the exported file before sharing. For a second look use `exiftool -a -u -G1 "your-export.jpeg"`.

Use `YYYY:MM:DD HH:MM:SS` for dates. GPS coordinates are optional. Enter decimal coordinates using negative values for south or west, or leave both fields blank to omit GPS coordinates. Clear both fields together to remove existing coordinates.

## Privacy boundaries

Exports check tags and dimensions and verify the written file with SHA-256. The 128 MiB export limit applies to the input. Use ordinary, single-frame photos. Animated PNG and detected motion or multi-picture JPEG files are unsupported. Removing orientation and colour profiles may change appearance. Inspect the result. Visible details, hidden data in pixels, filesystem dates and prior copies can still reveal information. This tool cannot guarantee anonymity.

## Run from source

Install dependencies with `sudo apt install python3 python3-tk libimage-exiftool-perl libjpeg-turbo-progs xdg-utils`. Run `python3 expunge.py`. See [RELEASING.md](RELEASING.md) for tests, building and distribution.

Concept, design direction and hands-on testing by Blue Investigator. Developed with AI assistance from ChatGPT and Codex. MIT licence in LICENSE. External tools are installed separately under their own licences.
