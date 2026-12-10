# BMDBattle

English · [Français](README.fr.md)

A Blender extension by **EnneiteG** for editing the BMD models in the 2025
remaster of *Star Wars Episode I: Jedi Power Battles*. Reshape an existing
model or build one from scratch, export it with its textures, then reopen the
exported BMD in Blender to keep working on it.
You can also import [J3D levels](docs/USER_GUIDE.md#edit-j3d-level-collisions)
and export edited static collisions.

**Tested Blender versions:** 5.2.2 LTS and 5.3.0.

To try your exported mod in the game, you can install it with
[Battle Mod Manager](https://github.com/EnneiteG/Battle-Mod-Manager).

## Why I made BMDBattle

I first played *Jedi Power Battles* on the original PlayStation. When I played
the 2025 remaster, it left me wanting more. I wanted to be able to change the
game myself and add the things that mattered to me, so I spent time building
this extension. I hope you find it useful and that it helps you make some
great mods of your own.

## Getting started

Use the installable ZIP from [Releases](https://github.com/EnneiteG/BMDBattle/releases)
or build the current source below.
In Blender, open **Preferences → Get Extensions**, choose **Install from
Disk** from the menu, and select the extension ZIP. In the 3D Viewport, press
**N**, open **BMDBattle**, and click **Import BMD** to load your first model.

[User guide](docs/USER_GUIDE.md) · [Known limitations](docs/USER_GUIDE.md#known-limitations)

## Building from source

With Python 3.11 or later, run:

```shell
python -B tools/build_extension.py
python -B -m unittest discover -s tests -v
```

The first command writes the installable ZIP to `dist/`; the second runs the
packaging tests.

## License

[GPL-3.0-or-later](BMDBattle/COPYING) · [Credits and third-party FBX notices](BMDBattle/LICENSE.txt)
