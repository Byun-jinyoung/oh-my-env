# Showing a file from a remote server (oh-my-env)

<!-- shared:remote-viewer -->
- On a remote Linux server, show a file with `herdr-view <file>`; never `viewer-image`, `viewer-3d`, `viewer-html` or `viewer-pdf`, which are Mac only.
- `herdr-view` asks the Mac to open the file next to that terminal and prints a Cmd-clickable path (`--print` only prints).
- A PDF has no Cmd-click handler: run `herdr-view` again to retry.
<!-- /shared:remote-viewer -->
