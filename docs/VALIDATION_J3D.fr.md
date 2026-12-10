# Validation J3D — BMDBattle 0.6.50

## Contrôle du format

Le corpus GOG contient 27 niveaux et 242 blocs, avec deux identifiants
`B3D_VER` (`0x5105`, `0x5205`). Le codec lit 279 729 placements de polygones,
soit 519 636 triangles Blender. Les 27 fichiers restent identiques octet pour
octet à l’aller-retour sans édition. Dans Blender 5.2.2, la construction puis
la relecture des maillages de collision des 27 niveaux ne détectent aucune
édition parasite.

Deux essais de modification géométrique portent sur des sommets encodés :

| Fichier | Modification en coordonnées locales du jeu | Contrôle indépendant |
|---|---|---|
| Ruins | Descripteur `0x44AA4`, premier sommet : `(0,128,0)` → `(0,136,0)` | Normale signée sur 10 bits : `(446,223,-112)` → `(453,213,-100)`. Seuls `0x44AA8–0x44AAA` et `0x500E3` changent pour la pente seule. |
| Council | Premier placement, `(48,200,256)` → `(48,208,256)` et inversion du bit `0x10000` | Différences limitées à `0x1C12`, `0x1C14–0x1C16` et `0x10A49` ; les 960 autres placements restent identiques. |

Essai d’attribut distinct : à `0x449CC` dans Ruins, passer de `0x10000` à
`0` sur les trois placements change uniquement l’octet `0x449CE`.
Les six triangles Blender correspondent aux entrées `0x201A0`, `0x207C8`
et `0x1941C`. Une édition incohérente entre ces triangles est refusée.

Un essai distinct ajoute un bloc synthétique `EXTRA` à un J3D Arena détaché.
Après sauvegarde, suppression de cette entrée temporaire et réouverture du
`.blend`, les avertissements d’annexes absentes et le bloc sont conservés.
L’export complet a la même empreinte :
`14bc6951e2e213c44357ab9151c3c54a7a8e8ef5848468d70a5af37516382241`.

## Extension installée

Le ZIP de distribution contient 95 fichiers, tous comparés aux sources.
SHA-256 : `51deb441450741de843ae613b56ffb3be15eaece532e997fa44da57c0d67059a`.
Après installation dans un profil vierge de Blender 5.3.0 :

- **Ruins** : sauvegarde et réouverture de la scène, 26 770 triangles de
  collision, 4 maillages visuels ; export intact de 336 312 octets.
- **Arena** : 107 652 octets identiques à l’original, SHA-256
  `533021e4a4d04a7fa6083147f58eedf8669858c6873128bd5657beaf7af7f311`.
- **Ruins modifié** : pente seule, SHA-256
  `7ebcebc8bae38fbbc63ce2a41725a80b33cac933104fc3ebb9233ebd4c2af52d` ;
  attribut seul, SHA-256
  `e1643d8f8182ba1f42bdd5c816d1fc4ab66e2a70c18966a2418e6c7650bb2c55`.
  Les deux fichiers correspondent en intégralité aux octets attendus.
- **Refus sans écriture** : source incompatible, destination existante,
  édition partielle d’un descripteur partagé, changement de cellule ou de
  topologie. **Non-régression** : panneau bilingue, BMD texturé, FBX de
  niveau, PWR et refus d’écrasement. Les cinq tests Python passent.
- **Aperçu sous Blender 5.2.2** : Ruins, Fed, Arena et Mini2 vérifiés
  après réouverture, dont Mini2 par JPX. Le décor de Ruins compte
  56 921 faces et référence 70 textures. Les tests de modification du
  décor (sommet, UV, couleur, transformation et shader) sont refusés à l’export.

## Reproduire

Depuis `Extension Blender/Source`, lancer `python -B -m unittest discover -s
tests -v` puis `python -B tools/build_extension.py`. Installer le ZIP dans
Blender et lancer, dans un profil de test :

```shell
blender -b --factory-startup --python-exit-code 1 -P tests/blender_j3d.py -- "<chemin vers res/level/W3D>"
blender -b --factory-startup --python-exit-code 1 -P tests/blender_sidebar.py
```

Le test J3D utilise les opérateurs installés, enregistre et rouvre un projet
temporaire, puis compare les fichiers complets à des résultats calculés sans
importer le codec. Les fichiers d’entrée restent en lecture seule.

## Portée

Les contrôles portent sur les données et le parcours Blender. Aucune séance
en jeu, variante de gameplay ou correction du rebord de Ruins n’est incluse.
Le cas `0x449CC` vérifie précisément la portée **partagée** de l’édition.
