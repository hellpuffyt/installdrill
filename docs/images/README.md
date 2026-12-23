# How the pictures were made

Every picture shows the unchanged output of the command at its top, run on macOS 27.0.1 with pnpm
11.17.0. `tools/pictures.py` runs the command in a pseudo-terminal and draws the text with a headless
Chromium. From the main directory of the repository, with installdrill installed:

```sh
export CHROMIUM=/path/to/chrome-headless-shell
python tools/pictures.py main 78 'installdrill examples/pnpm; echo "exit code $?"'
python tools/pictures.py fixed 78 'installdrill examples/pnpm-fixed; echo "exit code $?"'
python tools/pictures.py social 78 'installdrill examples/pnpm --check fresh --check runner --check script'
```

`social.png` (1280x640) is the preview image of the repository. Its title and its first line of text
are not program output.
