# baras-maps

Map images for the combat replay in [BARAS](https://github.com/baras-app/baras). The app downloads the pages of
an area the first time a fight there is replayed, and keeps them.

- `maps/<area>__<page>.webp`: one image per map page of an area.
- `pages.v2.toml`: every page with the world rectangle and height range it covers (metres, combat-log
  coordinates), smallest first.
- `pages.toml`: the index of BARAS up to v2026.11.27, kept as it is for those releases.
- `extract_maps.py`: generates both from the game client. Run `just extract-maps` in the BARAS repository
  after a game patch; do not edit the output by hand.

The app reads `pages.v2.toml` and the images from the `main` branch, so a push here reaches users without an
app release. File names are permanent: the app never re-downloads an image it already has.

## Disclaimer

BARAS is a fan-made project and is not affiliated with, endorsed by, or connected to Electronic Arts Inc., Broadsword Online Games Inc., or Lucasfilm Ltd.

Star Wars: The Old Republic and all related properties, including logos, character names, and game assets, are trademarks or registered trademarks of Lucasfilm Ltd. and/or Electronic Arts Inc. The map images in this repository are game assets and remain the property of their owners.

This project is provided free of charge for personal, non-commercial use only.
