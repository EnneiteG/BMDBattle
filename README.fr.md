# BMDBattle

[English](README.md) · Français

Une extension Blender par **EnneiteG** pour modifier les modèles BMD du
remaster de 2025 de *Star Wars Episode I: Jedi Power Battles*. Remodelez un
modèle existant ou créez-en un de zéro, exportez-le avec ses textures, puis
rouvrez le BMD dans Blender pour poursuivre vos retouches.
L’extension importe aussi les [niveaux J3D](docs/USER_GUIDE.fr.md#modifier-les-collisions-dun-niveau-j3d)
et réexporte leurs collisions statiques après édition.

**Versions de Blender testées :** 5.2.2 LTS et 5.3.0.

Pour essayer votre mod en jeu après l’export, vous pouvez l’installer avec
[Battle Mod Manager](https://github.com/EnneiteG/Battle-Mod-Manager).

## Pourquoi j’ai créé BMDBattle

J’ai découvert *Jedi Power Battles* sur la première PlayStation. Quand j’ai
joué au remaster de 2025, je suis resté sur ma faim. J’avais envie de pouvoir
modifier le jeu moi-même pour y ajouter ce qui me tenait à cœur. C’est pour
ça que j’ai pris le temps de développer cette extension. J’espère qu’elle
vous sera utile et qu’elle vous permettra de créer de super mods à votre tour.

## Premiers pas

Utilisez le ZIP installable des [releases GitHub](https://github.com/EnneiteG/BMDBattle/releases)
ou construisez celui de la source actuelle avec la commande ci-dessous.
Dans **Préférences → Extensions**, ouvrez le menu **Installer depuis le disque**
et choisissez le ZIP de l’extension. Dans la vue 3D, appuyez sur **N**, ouvrez
**BMDBattle**, puis cliquez sur **Importer BMD** pour charger un premier modèle.

[Guide utilisateur](docs/USER_GUIDE.fr.md) · [Limites détaillées](docs/USER_GUIDE.fr.md#limites-connues)

## Construire le ZIP depuis les sources

Avec Python 3.11 ou ultérieur :

```shell
python -B tools/build_extension.py
python -B -m unittest discover -s tests -v
```

La première commande écrit le ZIP installable dans `dist/` ; la seconde lance
les tests de packaging.

## Licence

[GPL-3.0-or-later](BMDBattle/COPYING) · [Crédits et attribution du code FBX tiers](BMDBattle/LICENSE.txt)
