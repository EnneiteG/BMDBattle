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
## Edit J3D level collisions

Open **N → BMDBattle → J3D → Import JPB level (.j3d)** and choose a file
under `res/level/W3D`. The level collection holds the collision mesh, a separate
visual collection, the original path and hash, the chunk inventory and a
lossless embedded copy of the J3D. Import warnings remain on the collection.

Select **J3D Collision**. In Edit Mode select faces, then open
**N → BMDBattle → J3D → Face properties**. Click **Slope slide** or **Liquid
surface** to toggle just that bit. A mixed selection shows a count and
**Enable on all** / **Remove from all**. The icon beside each tag selects
visible matching faces of this mesh. Undo with Ctrl+Z. Return to Object Mode
and export normally: local tag edits automatically rebuild when needed.
**Technical details** shows raw words; source raycast exclusion is read-only.

In the Spreadsheet's Face domain, `j3d_descriptor`
is the surface attribute word's file offset; `j3d_instance` identifies a
placement. In Object Mode, **Select shared collision faces** takes a hex
offset and selects every use in Edit Mode. Ruins descriptor `449CC` is used
in **three** placements (cells 211/73 through 211/75).

Move encodable vertices in Edit Mode to change a slope, preserving face order
and topology. Blender XYZ = (−game X, game Z, game Y) × 0.01; the packed vertex
format imposes further steps. **Select all uses of these vertices** extends
your selection to vertices backed by the same packed words. In the Point
domain, `j3d_vertex_offset = -1` marks fixed vertices. Keep quads planar.
Return to Object Mode. **Set shared surface
flags** takes a hex descriptor offset and the complete new hex attribute word.
In the export dialog, **Snap edits to collision grid** rounds moved vertices in
the J3D only. Packed vertices use a horizontal step of `0.16` Blender units;
their vertical step depends on the part. Snapping does not move a vertex back
inside its cell or propagate edits to other uses of a shared vertex.

**Rebuild edited collision surfaces** supports merging, subdividing, adding
and deleting faces, or moving one placement without editing its shared
copies. Use it with existing `.blend` files too. On import, **Weld matching
J3D seams** joins compatible two-face edges and enables rebuild automatically.
Edited triangles are clipped to static cells and quantized on export. A new
face without source identity inherits from the nearest original triangle
centroid; duplicate a known face to explicitly inherit its properties.
Loose vertices, unoccupied cells, direct world quads, event-linked parts
and over-capacity records cannot be rebuilt. A new vertical band within
a static cell is supported. New imports expose `j3d_source_liquid` and
`j3d_source_skips_raycast` as face attributes, independent of visual materials.

**Export edited JPB level (.j3d)** can replace a previous export: choose the
same file and confirm replacement in Blender. The imported source remains protected. With several
levels open, activate an object of the intended level. Cell moves, changes in
topology, object transforms and incompatible edits to shared storage are
rejected. Visual FBX, scripts, cameras and pickups are not rebuilt.

The static preview comes from the companion FBX, or the legacy JPX when
the FBX is absent and placement is known. Visual sources, CAM and PWR
files are inventoried in `j3d_dependencies` on the visual collection.
Textures remain linked to disk. Other J3D gameplay chunks remain embedded
without being converted into editable objects.
