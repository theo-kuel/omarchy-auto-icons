# Auto Icons for Omarchy

Auto Icons brings third-party app icons into Omarchy's Papercraft and Arcade styles. It runs in the background and generates theme-aware icons offline from locally installed artwork.

## Why Auto Icons?

Omarchy recolors applications that have a matching icon template. New desktop apps, web apps, Flatpaks, and AppImages can still show their original icons when there is no template. Those icons keep their own colors when you switch themes, which can make the application menu look inconsistent. Creating each template by hand means finding the source artwork, tracing the design, and wiring it into the launcher.

Auto Icons automates that work. It uses existing system and hand-authored templates first. For unmatched apps, it traces the local artwork into an SVG template, retaining recognizable shapes and using shades of the system accent to tone down brand colors while keeping details legible. Omarchy recolors the resulting icon whenever you switch themes. If the launcher has no usable local artwork, Auto Icons creates an initial in the same style.

## Arcade support

Select Arcade in Omarchy's icon settings or run `omarchy icons set arcade`. Auto Icons draws missing icons on a crisp pixel grid with a dark outline, using the current Omarchy palette. Papercraft uses smooth vector outlines. You can switch icon sets without reinstalling the plugin.

## App menu before and after

Both screenshots show the Papercraft app menu in Tokyo Night. Existing system icons appear in both views.

| Before Auto Icons | After Auto Icons |
| --- | --- |
| Apps without Papercraft templates keep their original colors. | Generated icons use the theme accent and retain recognizable shapes. |
| ![Omarchy app menu with original third-party icon colors](docs/app-menu-before.png) | ![Omarchy app menu with Auto Icons applied](docs/app-menu-after.png) |

The before view was recreated by temporarily disabling Auto Icons and its supplemental templates.

## Requirements

- An Omarchy release with third-party service plugins and the icon template renderer
- Arch packages: `python-pillow`, `potrace`, `librsvg`
- Optional: `squashfs-tools` for Type 2 AppImages with only embedded artwork

No internet access is used by the plugin. If the source icon is unavailable or unreadable, an initial is used. Detailed raster artwork can lose texture during tracing.

## Install

Enabling this service authorizes it to update the Icon field of eligible user launchers and create local overrides for eligible package launchers. Disable and remove its generated files using the commands below.

Install the required packages, then install and enable Auto Icons in one command. Omarchy may prompt for permission to install missing packages.

```sh
omarchy pkg add python-pillow potrace librsvg && omarchy plugin add https://github.com/theo-kuel/omarchy-auto-icons --enable --yes
```

If the packages are already installed, use:

```sh
omarchy plugin add https://github.com/theo-kuel/omarchy-auto-icons --enable --yes
```

The first scan starts automatically. Subsequent additions and icon updates are processed in the background. For a manual scan:

```sh
python -B ~/.config/omarchy/plugins/kerry.auto-icons/auto_icons.py
```

## Scope

- Follows the visible application's desktop entry and local XDG icon directories. Local launchers, browser web apps, Flatpak exports, and AppImage managers that install a desktop file are supported. A standalone AppImage without a menu entry is outside its scope.
- A Type 2 AppImage may supply its artwork through its embedded .DirIcon or a top-level icon matching the desktop entry. It is read with unsquashfs and is never executed. Type 1 images and layouts outside those paths use normal local artwork lookup or the fallback.
- Existing templates in the selected icon set take precedence. Applications sharing the same source icon name get separate generated IDs. A native package and a Flatpak with the same icon name prefer artwork from their own data roots.
- Generated SVG templates live under `~/.config/omarchy/icons/{papercraft,arcade}`. Other icon sets show the original-color fallback for managed entries. Stock files are left intact. Package launchers use an XDG user override, and user-owned launchers get an annotated Icon field. Edits to managed launchers are respected. Generated artwork for removed applications is cleaned up on the next scan.
- Rootless Flatpak default export locations are scanned along with paths from XDG_DATA_DIRS. For custom installations, include the export directory in XDG_DATA_DIRS so Omarchy itself can see the applications.
- The watcher uses desktop-entry changes and a one-minute reconciliation for icon-only changes. SVG decoding is bounded, and only paths produced by the local tracer are written to the template.

## Disable and remove

Disabling stops automation and keeps the generated icons. To restore original launcher references and remove generated files, run:

```sh
omarchy plugin disable kerry.auto-icons
python -B ~/.config/omarchy/plugins/kerry.auto-icons/auto_icons.py --remove-generated
```

## Test

```sh
python -B -m unittest discover -s tests -v
omarchy plugin validate .
```
