"""BMDBattle Blender extension; metadata lives in blender_manifest.toml."""


def register():
    from .blender import ui

    ui.register()


def unregister():
    from .blender import ui

    ui.unregister()
