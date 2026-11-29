# Frame for Kodi

Frame is a remote-first Kodi skin maintained by Sumit Trehan and based on [Nimbus](https://github.com/ivarbrandt/skin.nimbus) by Ivar Brandt. The builder uses pinned versions of Nimbus and the [Nimbus Helper](https://github.com/ivarbrandt/script.nimbus.helper).

## Kodi installation and updates

1. In **Settings → File manager → Add source**, add `https://greatcoder88.github.io/frame-kodi-skin/` and name the source **Frame**.
2. In **Add-ons → Install from zip file → Frame**, select `repository.frame-1.0.0.zip`.
3. For a new installation, open **Install from repository → Frame Repository → Look and feel → Skin → Frame**. If Frame is already installed from the old repository, open **Frame → Information → Update** and select the version from **Frame Repository**.

The add-on IDs are `skin.frame` and `script.frame.nimbus`.

## Building

Run `python tools/build_frame.py` to build and validate both ZIPs. Run `python tools/build_repository.py --base https://greatcoder88.github.io/frame-kodi-skin` to assemble the Kodi feed. GitHub Actions publishes the generated feed through GitHub Pages.

See [LICENSE.txt](LICENSE.txt) for upstream code and artwork terms.
