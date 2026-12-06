# BMDBattle user guide

English · [Français](USER_GUIDE.fr.md)

BMDBattle by **EnneiteG** reads and writes BMD models for the remaster of
*Jedi Power Battles*. These are not Nintendo J3D2 BMD files.

## Installation

In Blender’s preferences, choose **Install from Disk** and select the ZIP
without extracting it. Open the **BMDBattle** tab in the 3D Viewport sidebar
(**N**). To build the ZIP yourself, see the [README](../README.md).
The sidebar follows Blender’s interface language (English or French).

## Edit an existing BMD

1. At the top of the sidebar, set **Game installation folder** to the folder
   containing `res`. Set **Mod output folder** below it to a separate folder.
2. Click **Import BMD**. It imports the mesh, pivots, armature if present,
   and any external textures it can resolve.
   From 0.6.47, game up (Y) points up in Blender (Z) for every new import.
   The model's parent carries the rotation; you don't need to apply it to the
   mesh before exporting.
3. Edit the shape, materials or texture placement (UVs) directly on the
   imported mesh. On models imported with 0.6.46 or later, paint on the
   image under the UV islands: their orientation matches the textured model.
   Meshes imported with earlier versions keep their original UV orientation.
4. Return to Object Mode. Under **BMD**, choose **Export BMD to mod** to write
   the active mesh and its textures. If the model parent is active, also select
   its mesh: only the mesh is exported. **Save BMD separately…** opens a file
   picker if you only need the BMD.

If export cannot identify the original vertex after duplication or extrusion,
enable **Rebuild from current mesh** in the export dialog. For a static model,
this writes a new BMD from the mesh faces, UVs and colors. Original command
records are not retained. Leave it unchecked for edits that must preserve them.

## Create a model from scratch

- **Static object:** create a mesh with faces, UVs and a single assigned
  material. If you supply its image, a new static model needs no game directory.
- **Humanoid:** under **Armatures**, choose **Create humanoid armature** and
  adjust the pivots. Select the rig, then the mesh (active object), and click
  **Bind selected mesh to armature**. This adds an Armature modifier and vertex
  groups. Unlike **Ctrl+P → With Automatic Weights**, it does not calculate
  weights or change the mesh’s parent. In Edit Mode, select the vertices for
  one bone, choose its vertex group, set **Weight** to `1.0`, and click **Assign**.
  Each vertex must belong to just one deforming bone at full weight.
- **Vehicle or other non-humanoid:** use **Create armature from reference BMD…**
  to take the hierarchy, pivots and bone roles from a reference BMD. Build
  your own geometry around that rig. In Object Mode, select just the new mesh
  and the reference rig, then click **Bind mesh to reference armature**. Assign
  the weights as above. This does not copy the donor’s bodywork,
  collision geometry or all its rendering commands.

The game supplies animations from external CAD files. Blender Actions are not
saved in the BMD. Choose the model filename the game should replace (for
example, `obi_wan.bmd`); your Blender object can have a different name.

## Textures and mod folders

1. In the material properties, choose **BMD image**, assign the material to
   the faces, and lay out the UVs. The full Blender shader graph is not exported.
2. Choose an empty mod folder outside the game installation. Its parent
   directory must already exist. **BMD filename** is the name to write into
   `res/MODEL/` and replace in the game. Leave it blank on an imported model
   to use its original filename.
3. Click **Export BMD to mod**. For a character with a custom image,
   the result looks like this:

   ```text
   MyMod/
   └── res/MODEL/
       ├── obi_wan.bmd
       └── tga/my_character.tga
   ```

The BMD stores the texture name; the image stays in a separate file. The
extension places new images in `res/MODEL/tga/`. If the model reuses a texture
already in the game, you don’t need to copy it.

The **FBX** and **.pwr** sections export to the same mod folder. For a level
FBX, enter its name (for example `fed`) to write `res/level/jpx/fed/fed.fbx`.
For power-ups, select the imported PWR level or its markers to write the
original filename under `res/level/powerups/`. You can add several distinct
files to one mod; existing files are not overwritten.

## Install your mod

Close the game, then choose one of these methods:

- **With [Battle Mod Manager](https://github.com/EnneiteG/Battle-Mod-Manager/releases):**
  add the exported folder (`MyMod` in the example),
  check the mod, then click **Install**.
- **By hand:** back up the original files you’re replacing, then copy the
  **contents** of `MyMod` into the game’s installation folder, keeping the
  subfolders in place. The BMD goes in `res/MODEL/` and any textures go in
  `res/MODEL/tga/`.

To update your mod, export it to a **new empty folder**. Use **Update** in
the manager, or copy the files over again if you installed by hand. Keep
your backup of the originals.

## Armature pivots

New imports, humanoid templates and reference rigs point bones toward the next
joint and connect them where appropriate. Branches, attachments and coincident
pivots may remain unconnected. **The head is the native pivot; the tail is a
Blender display and editing aid.**

When pivot editing is supported, move the shared endpoint in Edit Mode rather
than moving the entire connected bone. Existing `.blend` files retain their
bone axes and Actions. To use the new axes, reimport the BMD and regenerate
Actions from its CAD.

## Known limitations

- **Animations:** the extension does not export animations made in Blender.
  A character can use the game’s existing animations if its skeleton is compatible.
- **Joints:** each vertex must follow a single bone. A vertex at the elbow,
  for example, can’t follow the upper arm halfway and the forearm halfway.
- **Existing models:** some models let you reshape several parts together;
  other models may refuse a similar edit on export. The file `skin2.bmd` is
  not supported.
- **Fine details:** a very thin face can collapse on export if its vertices
  are too close together for the game’s file format to tell them apart.
- **Collisions:** cutting a visible opening in a model doesn’t necessarily
  mean the player can walk through it in the game.
