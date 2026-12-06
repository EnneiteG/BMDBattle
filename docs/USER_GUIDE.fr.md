# BMDBattle — guide utilisateur

[English](USER_GUIDE.md) · Français

Extension Blender par **EnneiteG**, pour les BMD de *Jedi Power Battles
Remaster*. Le format n'est pas le BMD J3D2 des jeux Nintendo.

## Installation

Dans les préférences de Blender, choisir
**Installer depuis le disque**, puis son ZIP sans le décompresser.
Ouvrir le panneau **N → BMDBattle**.
Le panneau suit la langue de l’interface de Blender (français ou anglais).

Le [README](../README.fr.md) explique comment produire le ZIP depuis les sources.

## Modifier un BMD existant

1. En haut du panneau, choisir le **Dossier d’installation du jeu** : celui qui
   contient `res`. Le champ suivant, **Dossier de sortie du mod**, désigne un
   dossier distinct où seront écrits les fichiers du mod.
2. Cliquer **Importer BMD**. La structure présente, ses pivots et son armature
   sont importés automatiquement ; les textures externes disponibles sont lues.
   Depuis la version 0.6.47, le haut du jeu (Y) correspond au haut de Blender (Z)
   pour tous les nouveaux imports. La rotation est portée par le parent du modèle ;
   il n’est pas nécessaire de l’appliquer au maillage avant l’export.
3. Modifier la forme du modèle, ses matériaux ou le placement de ses textures
   (UV) directement sur le maillage importé. Depuis la version 0.6.46, peindre
   sur l’image sous les îlots UV : ils sont orientés comme la texture sur le
   modèle. Les maillages importés avec une ancienne version gardent leur orientation.
4. Revenir en mode Objet. Dans **BMD**, cliquer sur **Exporter le BMD vers le mod**
   pour exporter le maillage actif et ses textures. Si le parent du modèle est
   actif, sélectionner aussi son maillage : seul le maillage est exporté.
   **Enregistrer le BMD
   séparément…** ouvre un sélecteur pour exporter le BMD seul ailleurs.

Si l’export ne sait plus identifier le sommet d’origine après des duplications
ou des extrusions, cocher **Reconstruire depuis le maillage actuel** dans la
fenêtre d’export. Pour un modèle statique, cette option écrit un nouveau BMD
à partir des faces, des UV et des couleurs du maillage. Les données propres aux
commandes d’origine ne sont pas reprises. Laisser la case décochée pour une
retouche qui doit les préserver.

## Créer depuis une scène vide

- **Statique** : créer un maillage avec faces et UV. Le parcours neuf statique
  attend un matériau utilisé. Le dossier du jeu n'est pas nécessaire si les
  images requises sont fournies.
- **Humanoïde** : dans **Armatures**, cliquer sur **Créer une armature humanoïde**
  et adapter les pivots. Sélectionner l’armature puis le maillage (objet actif)
  et cliquer sur **Lier le maillage sélectionné à l’armature**. Le bouton ajoute
  un modificateur Armature et crée les groupes de sommets. Contrairement à
  **Ctrl+P → Avec des poids automatiques**, il ne calcule pas les poids et ne
  change pas le parent du maillage. En mode Édition, sélectionner les sommets
  d’un os, choisir son groupe, régler le **Poids** sur `1,0` et cliquer sur
  **Attribuer**. Chaque sommet doit suivre un seul os déformant, à plein poids.
- **Non-humanoïde** : créer une armature depuis le BMD de référence puis
  construire sa géométrie. En mode Objet, sélectionner uniquement le maillage
  neuf et l’armature de référence, puis cliquer sur **Lier le maillage à
  l’armature de référence**. Attribuer les poids comme ci-dessus.
  Ce parcours réutilise la hiérarchie/pivots/rôles,
  pas la carrosserie, les collisions ou toutes les commandes du donneur.
  Il ne garantit pas qu'une armature arbitraire accepte un CAD existant.

Le jeu choisit ses animations externes ; les Actions Blender ne sont pas
écrites dans le BMD. Un modèle neuf remplace une ressource que le jeu sait
charger, par exemple `obi_wan.bmd`. Ce nom cible est distinct du nom de l'objet.

## Textures et dossier installable

1. Dans le matériau, choisir l'**Image BMD**, assigner le matériau aux faces
   et régler les UV. Le graphe complet d'un shader Blender n'est pas exporté.
2. Choisir un **dossier de mod vide**, en dehors du dossier du jeu. Son dossier
   parent doit déjà exister. **Nom du fichier BMD** est le nom qui sera écrit
   dans `res/MODEL/` et que le jeu doit charger (par exemple `obi_wan.bmd`).
   Pour un modèle importé, laisser ce champ vide pour reprendre le nom source.
3. Cliquer sur **Exporter le BMD vers le mod**.

```text
MonMod/
└── res/
    └── MODEL/
        ├── obi_wan.bmd
        └── tga/
            └── mon_personnage.tga
```

Le BMD conserve le nom de la texture ; l’image reste un fichier séparé.
L’extension place les nouvelles images dans `res/MODEL/tga/`. Si le modèle
réutilise une texture déjà présente dans le jeu, il n’est pas nécessaire de la recopier.

Les sections **FBX** et **.pwr** exportent dans le même dossier de mod. Pour
un FBX de niveau, saisir son nom (par exemple `fed`) : le fichier sera écrit
dans `res/level/jpx/fed/fed.fbx`. Pour les bonus, sélectionner le niveau PWR
importé ou ses marqueurs : `res/level/powerups/` recevra le fichier sous son
nom d’origine. On peut ajouter plusieurs fichiers distincts à un mod ; les
exports ne remplacent pas un fichier existant.

## Installer le mod

Fermer le jeu, puis choisir l’une des deux méthodes :

- **Avec [Battle Mod Manager](https://github.com/EnneiteG/Battle-Mod-Manager/releases) :**
  ajouter le dossier exporté (`MonMod` dans
  l’exemple), cocher le mod, puis cliquer sur **Installer**.
- **À la main :** sauvegarder les fichiers d’origine à remplacer, puis copier
  le **contenu** de `MonMod` à la racine du jeu en conservant les sous-dossiers.
  Le BMD doit se retrouver dans `res/MODEL/` et les éventuelles textures dans
  `res/MODEL/tga/`.

Pour mettre le mod à jour, exporter la nouvelle version dans **un autre dossier
vide**, puis choisir **Mettre à jour…** dans le gestionnaire ou refaire la copie
manuelle en gardant la sauvegarde des originaux.

## Armatures orientées

Les nouveaux imports, gabarits et armatures de référence orientent les os vers
les articulations suivantes et connectent les continuations pertinentes.
Les embranchements, attaches et pivots coïncidents peuvent rester non connectés.
**La tête est le pivot ; la queue est une représentation Blender.**

Pour déplacer un pivot connecté dans un parcours qui autorise son édition,
déplacer le point partagé en mode Édition, pas l'os entier. Les anciens
`.blend` conservent leurs axes et Actions ; pour la nouvelle présentation,
réimporter et régénérer les Actions depuis le CAD. Ne pas réorienter
manuellement une ancienne armature animée en supposant les poses inchangées.

## Limites connues

- **Animations :** l’extension n’exporte pas les animations créées dans
  Blender. Un personnage peut utiliser les animations du jeu si son squelette
  est compatible.
- **Articulations :** chaque sommet doit être attaché à un seul os. Un sommet
  placé au coude, par exemple, ne peut pas suivre à moitié le bras et à moitié
  l’avant-bras.
- **Modèles existants :** certains modèles permettent de remodeler plusieurs
  pièces ensemble ; sur d’autres, un changement similaire peut être refusé à
  l’export. Le fichier `skin2.bmd` n’est pas pris en charge.
- **Détails fins :** une face très fine peut s’aplatir à l’export si ses
  sommets sont trop proches pour être distingués dans le fichier du jeu.
- **Collisions :** créer une ouverture visible dans un modèle ne garantit
  pas que le personnage pourra passer à travers en jeu.
