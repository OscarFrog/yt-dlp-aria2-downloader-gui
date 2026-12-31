# yt-dlp aria2 downloader

[![Validation Shell](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/actions/workflows/shell.yml/badge.svg)](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/actions/workflows/shell.yml)

[English version](README.md)

Téléchargez une vidéo ou sa piste audio sous **Fedora 45 Workstation x86_64**, avec une interface
Zenity simple ou depuis le terminal. Collez une URL, choisissez les pistes et
le dossier de destination, puis suivez le téléchargement et le traitement.

- **Vidéo :** meilleures pistes vidéo et audio disponibles, réunies dans un MKV.
- **Audio :** meilleure piste disponible, en conservant son format source lorsque possible.
- **Langues :** choix indépendants des audios et sous-titres sur les sites compatibles.
- **Au quotidien :** préférences mémorisées, annulation et téléchargements indépendants simultanés.

La version de développement actuelle est la **2.4.8**.
La dernière release de paquets publiée est la **2.4.8**.

## Sommaire

[Captures d'écran](#captures-décran) · [Installation](#installation-recommandée) ·
[Premiers pas](#premiers-pas) · [Audio et sous-titres](#audio-et-sous-titres) ·
[Terminal](#utilisation-en-ligne-de-commande) · [Dépannage](#dépannage-essentiel) ·
[Documentation complémentaire](#documentation-complémentaire)

## Captures d'écran

Véritables fenêtres Zenity avec des données de démonstration. Les libellés de
l'interface sont en anglais ; l'apparence dépend du thème du bureau. La
progression présentée est une démonstration, pas une mesure de performances.

| Coller une URL | Suivre la progression |
| --- | --- |
| ![Fenêtre de saisie prête à recevoir une URL vidéo](https://raw.githubusercontent.com/OscarFrog/yt-dlp-aria2-downloader-gui/main/docs/images/readme-url.png) | ![Fenêtre de progression du téléchargement avec le bouton Cancel](https://raw.githubusercontent.com/OscarFrog/yt-dlp-aria2-downloader-gui/main/docs/images/readme-progress.png) |

| Choisir les pistes audio | Choisir les sous-titres |
| --- | --- |
| ![Liste des pistes audio avec les langues disponibles et le bouton Continue](https://raw.githubusercontent.com/OscarFrog/yt-dlp-aria2-downloader-gui/main/docs/images/readme-audio.png) | ![Liste des sous-titres avec l'option No subtitles](https://raw.githubusercontent.com/OscarFrog/yt-dlp-aria2-downloader-gui/main/docs/images/readme-subtitles.png) |

| Choisir un dossier de destination | Consulter un journal d'erreur |
| --- | --- |
| ![Sélecteur du dossier de destination avec des dossiers de démonstration](https://raw.githubusercontent.com/OscarFrog/yt-dlp-aria2-downloader-gui/main/docs/images/readme-folder.png) | ![Visionneuse ouverte via View log, affichant une erreur d'espace disque simulée](https://raw.githubusercontent.com/OscarFrog/yt-dlp-aria2-downloader-gui/main/docs/images/readme-error-log.png) |

Le journal illustre une erreur d'espace disque simulée.

## Installation recommandée

Ouvrez la [dernière release GitHub](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/releases/latest).
Les noms ci-dessous correspondent à la release v2.4.8 actuellement publiée.
Fedora 45 x86_64 est la seule plateforme officiellement prise en charge. Seul un RPM portant la mention `.fc45.x86_64` convient à ce système. Si le RPM publié ci-dessous cible une version antérieure de Fedora, utilisez ce dépôt source sous Fedora 45 en attendant la publication du RPM Fedora 45.

| Système | Application à télécharger |
| --- | --- |
| Fedora 45 | [RPM](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/releases/download/v2.4.8/yt-dlp-aria2-downloader-gui-2.4.8-1.fc45.x86_64.rpm) |
| Sources portables | [ZIP](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/releases/download/v2.4.8/yt-dlp-aria2-downloader-gui-2.4.8.zip) |

### Fedora 45

Pour installer un RPM Fedora 45 publié, placez le RPM, `install-fedora.sh`, `SHA256SUMS` et `RPM-GPG-KEY-OscarFrog` de la même release immuable dans un répertoire vide.

```bash
sha256sum --ignore-missing --check SHA256SUMS
packages=(./*-1.fc45.x86_64.rpm)
(( ${#packages[@]} == 1 )) && [[ -f ${packages[0]} ]] && bash ./install-fedora.sh "${packages[0]}"
```

Si la dernière commande ne lance rien, vérifiez qu’un seul fichier du
répertoire courant correspond à `*-1.fc45.x86_64.rpm`. L’installateur
accepte un lien vers un fichier ordinaire dont le nom se termine par
`.rpm`. Il refuse un dossier portant ce suffixe avant d’examiner le
paquet (code 64).

Lancez l’installateur depuis votre compte, sans le préfixer par `sudo`.
Il appelle `sudo` pour les opérations système. Il refuse de démarrer sous
root (code 77), y compris pour un RPM de développement. Les runtimes sont
ainsi installés et vérifiés sous le compte qui utilisera l’application.

L’installateur a besoin de la commande `awk`, fournie par le paquet
`gawk` de Fedora. Après avoir contrôlé la plateforme, il vérifie la
présence des commandes requises, dont `awk` et `sudo`, avant d’ouvrir
le RPM. Il indique la première commande manquante de cette liste et se
termine alors avec le code 127. Si `grep`, `uname` ou `rpm` manque dès
la détection de la plateforme, il ne peut pas la confirmer et se termine
avec le code 69.

Utilisez le bootstrap plutôt qu'une installation directe du RPM sur une Fedora
fraîche. Il vérifie les signatures, active RPM Fusion Free si nécessaire,
remplace `ffmpeg-free` par le `ffmpeg` complet, installe les dépendances et
prépare les runtimes yt-dlp et Deno vérifiés propres à l'utilisateur.

L’installateur vérifie le RPM de l’application dans un trousseau isolé avant
d’activer RPM Fusion. Si `ffmpeg-free` est installé, DNF le remplace d’abord
par `ffmpeg`. Sinon, DNF demande `ffmpeg` et six autres dépendances ensemble.
L’installateur importe la clé de l’application seulement après la réussite
de cette transaction. L’installation du RPM de l’application résout ensuite
les dépendances restantes.

En cas d’interruption, consultez les avertissements et l’historique DNF.
Les changements apportés aux clés, dépôts et paquets partagés ne sont pas
annulés automatiquement.
Gardez le flux de sortie ouvert jusqu’à la fin de l’installation. Si le
programme qui lit la sortie ferme le tube trop tôt, l’installateur peut
s’arrêter avant d’afficher les derniers avertissements.
Si le nettoyage échoue, un dossier de préparation peut rester dans
`/tmp`. Le code 70 peut aussi survenir après l’installation du paquet.
Consultez le diagnostic et l’historique DNF avant de réessayer.

La révision du paquet de configuration RPM Fusion Free peut évoluer sous
Fedora 45. L’installateur vérifie le nom, l’époque RPM, la version de Fedora
et l’architecture. La signature du paquet téléchargé doit aussi être validée
avec le certificat attendu.
Si la base RPM locale ne permet pas de déterminer si RPM Fusion Free ou
`ffmpeg-free` est installé, l’installateur s’arrête et indique le contrôle en échec.

Si RPM ne peut pas confirmer l’installation de l’application ou de
`ffmpeg`, ou identifier le fournisseur de `ffmpeg`, l’installateur
indique le contrôle en échec et conserve le code de sortie de RPM.
Le rapport donne le fournisseur du paquet FFmpeg installé et la version
de la commande `ffmpeg` exécutée. Si vous avez plusieurs copies, vérifiez
laquelle votre `PATH` sélectionne.

Si l’installateur ne trouve pas une commande requise, vérifiez votre
`PATH`. Si le gestionnaire des programmes ne démarre pas, vérifiez que le
fichier indiqué existe et qu’il est exécutable.

L’installateur prépare yt-dlp et Deno après avoir vérifié les paquets
installés. Si cette mise à jour échoue, il indique l’étape concernée,
conserve le code de sortie du gestionnaire et s’arrête avant de chercher
les chemins des deux programmes.

Si la recherche du chemin ou la lecture de la version échoue pour yt-dlp
ou Deno, l’installateur nomme le programme concerné et conserve le code
de sortie de la commande en échec. Si la commande de version réussit mais
que la première ligne est vide, l’installateur renvoie le code 65.

Avant d’annoncer la réussite de l’installation, l’installateur vérifie
que l’application, FFmpeg et aria2 renvoient chacun une version. Si un
contrôle échoue ou si la première ligne est vide, il nomme le programme
concerné et se termine avec le code 65.

Avec le RPM, le lanceur et son icône sont installés automatiquement dans le menu des applications.
**Ne lancez pas `install-gui.sh` après l’installation d’un paquet.**
Pour remplacer une installation ZIP/Git, retirez d'abord son ancien lanceur
avec `./src/install-gui.sh uninstall` ou `./install-gui.sh uninstall` si le script est à la racine.

### Archive ZIP portable ou clone Git

<details>
<summary>Installer depuis le ZIP de release</summary>

Installez d'abord les [prérequis système](#prérequis). Téléchargez :

```text
yt-dlp-aria2-downloader-gui-2.4.8.zip
SHA256SUMS
```

```bash
sha256sum --ignore-missing --check SHA256SUMS
unzip yt-dlp-aria2-downloader-gui-2.4.8.zip
cd yt-dlp-aria2-downloader-gui-2.4.8
chmod +x test-static.sh tests/*.sh
(
  if [[ -d src ]]; then cd src || exit 1; fi
  chmod +x download-video.sh download-video-gui.sh runtime-manager.sh install-gui.sh
  ./install-gui.sh install
)
```

</details>

<details>
<summary>Installer avec Git</summary>

Installez d'abord les [prérequis système](#prérequis), puis exécutez :

```bash
git clone https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui.git
cd yt-dlp-aria2-downloader-gui
chmod +x src/download-video.sh src/download-video-gui.sh src/runtime-manager.sh src/install-gui.sh
chmod +x test-static.sh tests/*.sh
./src/install-gui.sh install
```

</details>

**Mise à jour du raccourci GNOME.** Après le passage à `src/` ou l’extraction
d’un nouveau ZIP, lancez `./src/install-gui.sh install` depuis la nouvelle copie.
Sinon, le raccourci peut disparaître du menu ou ouvrir l’ancienne version.
Conservez le dossier source utilisé par le raccourci.

Pour une copie ZIP ou Git, lancez les commandes depuis la racine du projet.
Si les scripts se trouvent à la racine, remplacez `./src/` par `./` dans
tout le guide, y compris pour la mise à jour du raccourci.

Si `install-gui.sh` signale que son programme auxiliaire a renvoyé le code
129, 130, 137 ou 143 pendant l’installation ou le retrait, vérifiez les fichiers
du lanceur avant de réessayer. La commande renvoie 1 même si les fichiers
ont déjà changé.

### Prérequis

Fedora 45 x86_64 pour les runtimes gérés, avec :

- Bash **5.3 ou plus récent**, Python **3.15 ou plus récent**, aria2 **1.37.0 ou plus récent** ;
- FFmpeg et `ffprobe`, Zenity, certificats CA, curl, GnuPG et unzip ;
- La commande `rpm` pour vérifier l’architecture, GNU coreutils/grep,
  diffutils (`cmp`), findutils et util-linux (`setsid`, `flock`) ;
- pidfds Linux et WNOWAIT utilisables, informations procfs des processus/threads lisibles.

L’interface graphique a besoin de l’utilitaire `locale` et d’une locale UTF-8
installée pour afficher les textes et les noms de fichiers Unicode. Si la
session utilise un autre encodage, l’interface adapte uniquement celui de
Zenity et conserve la langue des messages de la session. Sans locale UTF-8
disponible, elle signale une erreur avant d’ouvrir une fenêtre.

Les fichiers privés restent sur un stockage local. `/tmp` et `/var/tmp` doivent
tous deux utiliser ext4, XFS, Btrfs, ZFS ou tmpfs. L’espace de travail des médias
employé pour les autres destinations, comme les partages réseau, nécessite ext4,
XFS, Btrfs ou ZFS. Les autres systèmes de fichiers locaux, dont F2FS, sont
refusés pour ces fichiers privés.

Firefox avec une session YouTube authentifiée n'est nécessaire que pour le
profil YouTube HLS/Firefox explicitement sélectionné. Les installateurs de
paquets gèrent les dépendances système ; pour ZIP/Git, installez-les avec
les outils de votre distribution.

<details>
<summary>Vérification complémentaire de la release avec GitHub CLI</summary>

Remplacez `ARTEFACT` par le nom du fichier téléchargé :

```bash
gh attestation verify ./ARTEFACT -R OscarFrog/yt-dlp-aria2-downloader-gui
gh release verify v2.4.8 -R OscarFrog/yt-dlp-aria2-downloader-gui
gh release verify-asset v2.4.8 ./ARTEFACT -R OscarFrog/yt-dlp-aria2-downloader-gui
```

Les empreintes contrôlent l'intégrité des fichiers ; ces commandes vérifient
aussi leur provenance et l'identité de la release immuable. Consultez la
[sécurité des releases](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/blob/main/ARCHITECTURE.md#ci-and-release-trust-zones).

</details>

## Premiers pas

Ouvrez **yt-dlp aria2 downloader** depuis le menu des applications, ou lancez
la commande installée par le paquet :

```bash
yt-dlp-aria2-downloader-gui
```

Depuis un dossier ZIP ou Git, utilisez plutôt :

```bash
./src/download-video-gui.sh
```

1. Collez une URL vidéo. Les listes de lecture sont désactivées.
2. Choisissez **Complete video (MKV)** ou **Audio track (native format)**.
   Pour YouTube, le choix vidéo est **YouTube video - Firefox cookies (HLS/MKV)**.
3. Choisissez un dossier de destination, puis les pistes audio/sous-titres lorsqu'elles sont proposées.
4. La fenêtre de progression affiche le débit et le temps restant lorsque
   l’outil fournit une valeur reconnue pour chacun. **Cancel** demande l’arrêt.
   Si le fichier est déjà enregistré et le résultat confirmé, l’interface peut
   encore indiquer la fin du téléchargement. Dans ce cas, toute erreur de
   publication signalée reste prioritaire. Si le suivi de la progression
   échoue ou si l’application ne peut pas confirmer le résultat du
   téléchargement, vérifiez le dossier de destination avant de réessayer.
   Le fichier peut déjà s’y trouver. Si l’application vous avertit que le
   téléchargement est peut-être encore actif, attendez son arrêt avant
   de le relancer.
   Après un succès, utilisez
   **Open folder** (ouvrir le dossier), **New download** (nouveau téléchargement) ou **Close** (fermer).
   L’ouverture du dossier nécessite `xdg-open` du paquet `xdg-utils` et un
   gestionnaire de fichiers configuré. Si le dossier ne s’ouvre pas, si le
   nettoyage échoue ou si l’application n’est plus disponible pour un nouveau
   téléchargement, le fichier reste dans le dossier de destination.

Si la fenêtre de fin ou le terminal signale que le son atteint la fin
prévue mais que les dernières images n’ont pas pu être vérifiées, le
fichier est conservé. Vérifiez la fin de la vidéo. Un son qui se prolonge
après l’image peut être un choix de montage. Dans le terminal, cet
avertissement apparaît sur la sortie d’erreur.

### Vidéo YouTube HLS authentifiée

Ce profil réservé à la vidéo lit votre session Firefox locale et utilise
`youtube:player_client=web_safari` pour demander du HLS, puis remuxe en MKV sans
réencodage. Il ne stocke pas les cookies dans `gui.conf`. La disponibilité
dépend de votre session et de YouTube ; ce repli ne garantit pas l'accès et ne
remplace pas les plugins fournisseurs de PO Token. Le moteur CLI accepte
toujours le mode ordinaire `--mode video` pour YouTube.

Le flux HLS identifié comme étant en direct dans ses métadonnées est refusé dans
tous les profils, y compris YouTube HLS/Firefox, car yt-dlp pourrait transmettre
des URL et des en-têtes privés dans les arguments d'un processus FFmpeg.
Des métadonnées HLS insuffisantes ou contradictoires
sur le caractère en direct du flux sont également refusées. La découverte des métadonnées peut
avoir déjà contacté le site ; le refus intervient avant le
transfert du média et ne publie aucun résultat réussi. Utilisez un enregistrement
à la demande dont les métadonnées peuvent être validées.
Le HLS à la demande est transféré sans que yt-dlp ait accès à FFmpeg, puis
fusionné ou converti à partir des fichiers locaux. Un flux que seul FFmpeg peut
ouvrir est refusé avec `YTDLP_FFMPEG_REFUSED`. Les extraits, les médias partiels
et le RTMP sont refusés avec `TRANSPORT_UNSAFE`, car un programme externe
recevrait l'URL privée. Le refus du RTMP s’applique aussi lorsque les
métadonnées omettent le protocole ou indiquent une valeur nulle ou vide.
Si un fragment HLS ou DASH nécessaire reste indisponible après les tentatives,
le téléchargement échoue au lieu de publier un résultat incomplet.

## Audio et sous-titres

Sur les sites compatibles, **Complete video (MKV)** analyse les pistes disponibles.
Après une mise à jour, relancez l’analyse du programme si une ancienne
sélection est refusée. Avant de récupérer un manifeste, le logiciel vérifie
que toutes les références à ce manifeste prévoient les mêmes en-têtes HTTP.
Deux listes à cocher suivent : **Audio tracks**, puis **Subtitles**.
Chaque fenêtre comporte uniquement **Cancel** (annuler) et **Continue** (continuer) ;
continuer depuis les sous-titres lance le téléchargement.

- L'audio présélectionné privilégie une version originale identifiée de façon
  fiable. Si la VO est inconnue, il choisit le français, puis la piste par
  défaut du site ou une autre piste ordinaire, avec une explication. Vous pouvez
  sélectionner plusieurs pistes.
  Les codes de langue régionaux conservent leur région. Si une sélection enregistrée est refusée après la reconnaissance de codes équivalents comme `fra-ca` ou `nl` et `nld`, relancez l’analyse du programme. Un plan enregistré qui reste admis conserve les pistes confirmées. Une nouvelle analyse peut modifier la proposition de sous-titres même si l’identifiant de la piste audio reste le même.
- Les sous-titres dépendent de l'audio par défaut choisi : aucun pour le
  français ; sinon, des sous-titres français complets lorsqu'ils sont disponibles
  sans ambiguïté pour une langue identifiée de façon fiable. Ce choix reste modifiable.
  Les sous-titres conservent leur écriture et leur région lorsqu’elles sont
  indiquées, même uniquement dans la clé d’extracteur (par exemple `zh-Hans`,
  `pt-BR` ou `fr-CA-forced`). Si une ancienne sélection est refusée, relancez
  l’analyse du programme et choisissez à nouveau les pistes souhaitées.
- **No subtitles**, ou toutes les lignes de sous-titres décochées, produit un
  fichier sans aucune piste de sous-titres. Choisissez cette option ou des pistes
  précises. Cocher les deux crée un conflit : il faut corriger la sélection avant de télécharger.
- **Full** (complets) traduit les dialogues ; **Forced** (forcés) couvre certains
  passages et ne remplace pas une traduction complète. Les pistes restent
  activables ou désactivables dans votre lecteur.

Les listes contiennent les pistes distinctes admissibles après filtrage et déduplication.
Une même piste dont les adresses ne diffèrent que par le fragment de l’URL apparaît une seule fois.
Les sélections enregistrées avant ce changement nécessitent une nouvelle analyse.
Le téléchargeur écarte les sous-titres identifiés comme destinés aux personnes
sourdes ou malentendantes et les pistes de confort audio. L'audiodescription
est également exclue. Cette règle vaut pour la sélection automatique ou manuelle,
le choix de toutes les pistes et l’audio seul. Les autres pistes de la même
langue restent admissibles. Sans piste audio admissible, le téléchargement
s’arrête.
Sans indication distinctive, certaines pistes restent impossibles à reconnaître.
La disponibilité dépend du programme, du territoire et des droits.

Le MKV contient exactement les pistes choisies, sans réencodage vidéo ou audio.
Lors de l’assemblage des pistes sélectionnées, le téléchargeur compare les horodatages des paquets à ceux de la source.
Pour les cadences fractionnaires, il vérifie aussi le dernier paquet vidéo avant d’accepter un léger écart d’arrondi à la fin.
Si la dernière trame AAC est très courte, il peut aussi vérifier le délai d’encodage indiqué par les deux fichiers.
Si des temps de décodage contradictoires empêchent une correspondance fiable, il interrompt la publication du MKV.
La piste audio source peut omettre la langue ou la signaler comme inconnue avec le code `und`, en majuscules ou en minuscules.
Une balise de langue en double ou une langue signalée en désaccord avec la sélection interrompt aussi la publication.
Les balises des pistes et du conteneur final doivent contenir du texte et avoir des noms distincts, même si les majuscules diffèrent.
Les codes ISO équivalents, comme `bg` et `bul`, désignent la même langue.
Le MKV final ne doit conserver ni chapitres, ni titre ou langue sur la piste vidéo, ni indicateurs de piste supplémentaires.
Pour une piste audio sélectionnée comme **Undetermined language** (langue indéterminée), le MKV peut omettre la balise de langue. Le titre de la piste et son statut de piste par défaut sont toujours vérifiés.

Si le terminal ne peut pas afficher le résumé des pistes, le téléchargement
peut se poursuivre avec les pistes vérifiées. Des options de transfert
invalides bloquent toujours le téléchargement.

L’analyse des pistes peut suivre une redirection entre deux serveurs
de métadonnées publiques. Chaque serveur reçoit son propre nom d’hôte.
Avec un en-tête `Host` explicite, les redirections doivent conserver la même
origine (schéma, hôte et port).

Si un sous-titre sélectionné exige des en-têtes HTTP privés, choisissez un autre sous-titre ou **No subtitles**. Le téléchargeur natif ne peut pas garantir qu’une redirection respecte l’origine autorisée. Pour reprendre une sélection enregistrée avec l’ancienne politique du catalogue, relancez l’analyse du programme et confirmez les pistes souhaitées.

Les sous-titres utilisent le SRT UTF-8 en conservant le texte, les retours à la ligne
et les horaires. Les lignes vides supplémentaires entre les blocs ne changent
pas les répliques conservées. Si deux répliques se retrouvent accolées
malgré des fragments vides entre elles, le téléchargeur peut rétablir
le séparateur manquant après avoir comparé les deux répliques à la source.
Si FFmpeg supprime des répliques identiques aux mêmes horaires pendant la vérification,
le programme s’arrête avant le transfert audio ou vidéo. Choisissez une autre
piste de sous-titres ou **No subtitles**.
Les positions de la source ne sont pas conservées ; la présentation
dépend du lecteur. Une mise en forme/horloge non prise en charge ou une piste
manquante produit une erreur explicite.
Si la vérification des sous-titres ne peut pas aboutir, vérifiez que FFmpeg
est disponible et que le répertoire temporaire dispose de suffisamment
d’espace libre avant de réessayer.
Si la référence des sous-titres a été enregistrée mais que l’écriture du
résumé a échoué, vérifiez le terminal ou la destination du journal.
Le moteur indique que la préparation des sous-titres n’a pas abouti.
Le transfert audio et vidéo n’a pas encore commencé.

## Utilisation en ligne de commande

Les exemples suivants s'exécutent depuis un dossier ZIP/Git. Pour un RPM,
remplacez `./src/download-video.sh` par `yt-dlp-aria2-downloader`.
Remplacez l'adresse d'exemple par votre URL et conservez les guillemets.
Choisissez une destination sans saut de ligne. L’interface graphique et la
ligne de commande vérifient le chemin fourni et la cible des liens symboliques.
Avec `--result-file`, la même règle vaut pour le nom du fichier et le
chemin résolu de son dossier parent.

Vidéo complète :

```bash
./src/download-video.sh \
  --mode video \
  --output-dir "${HOME}/Videos" \
  'https://example.com/video'
```

Audio natif :

```bash
./src/download-video.sh \
  --mode audio \
  --output-dir "${HOME}/Music" \
  'https://example.com/video'
```

Pour les sources vidéo compatibles, ajoutez `--tracks-auto` pour les choix
automatiques, `--all-tracks` pour toutes les pistes admissibles ou `--no-subtitles`
pour omettre les sous-titres. Cette dernière option fonctionne aussi avec l'une
des deux premières. Les exclusions décrites plus haut s'appliquent.

YouTube HLS avec les cookies Firefox :

```bash
./src/download-video.sh \
  --mode video \
  --youtube-hls-firefox \
  --output-dir "${HOME}/Videos" \
  'https://www.youtube.com/watch?v=VIDEO_ID'
```

Aide et version :

```bash
./src/download-video.sh --help
./src/download-video.sh --version
```

Aide de la commande installée par paquet :

```bash
yt-dlp-aria2-downloader --help
```

Une fois le fichier et le reçu éventuel enregistrés, la perte du message
final ne change pas le code de sortie du téléchargement. Dans un script,
utilisez `--result-file` pour obtenir le chemin du fichier enregistré.

Séparez une option courte de sa valeur par un espace, comme dans `-m audio`.
Le moteur refuse `-maudio` avec le code 2 et indique que cette forme de
`-m` est incorrecte. Le diagnostic omet la valeur accolée.

Une URL positionnelle peut apparaître dans les arguments des processus. Utilisez
la GUI ou `--url-file FILE` avec un fichier privé vous appartenant si nécessaire.
Les URL contenant `utilisateur:motdepasse@hôte` sont refusées. Utilisez
`http://` ou `https://` en minuscules et encodez les espaces avec `%20`.
L’interface graphique retire les espaces en début et en fin de saisie.
Les caractères de contrôle bruts sont refusés, même aux extrémités.
La configuration personnelle et les plugins yt-dlp sont désactivés.

## Fichiers, annulation et confidentialité

- **Les médias terminés sont destinés à être lus par tous.** Après validation,
  le moteur demande la lecture pour tous les utilisateurs, même avec un masque
  restrictif (en général, passage de 0600 à 0644). Il n’ajoute aucun droit
  d’écriture ou d’exécution. Il laisse intacts les anciens fichiers, les
  transferts partiels, les journaux et les copies locales de récupération.
  Pour les médias personnels, choisissez un dossier privé. Les lecteurs
  doivent pouvoir traverser les dossiers parents. Sur Samba, le serveur,
  les options de montage et les listes de contrôle d’accès peuvent encore
  restreindre la lecture. Si le mode ne peut pas être confirmé, le moteur
  émet un avertissement et conserve le téléchargement.

- Des téléchargements indépendants peuvent partager une destination. Les demandes
  qui se recouvrent sont refusées tant que les fichiers sont réservés ; les résultats
  existants ne sont ni renommés ni adoptés silencieusement. Le traitement local
  présente une fenêtre de collision tardive avec d'autres programmes : il n'offre
  pas une garantie atomique de non-écrasement. La publication réseau/depuis un
  espace privé refuse les collisions tardives. [Détails](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/blob/main/ARCHITECTURE.md#shared-destination-reservations).
- Si le moteur ne peut pas vérifier les données de réservation, ouvrir un
  verrou de ressource ou le vérifier, il signale l’échec de la réservation
  avant le début du transfert.
- Si l’auxiliaire est interrompu pendant la recherche des dossiers de
  métadonnées ou de verrous, le choix de l’espace de travail ou du
  mode de transfert, le contrôle de l’espace libre, la préparation
  du plan aria2 ou la vérification de la destination native, le transfert
  ne démarre pas. La commande renvoie 129 pour HUP, 130 pour INT ou 143
  pour TERM.
- Si vous annulez pendant le choix des pistes, la préparation des sous-titres
  ou le contrôle de synchronisation, le moteur conserve le code d’interruption
  et n’affiche pas le message d’échec générique de cette étape.
- Les titres comme `… et la suite` et `Chanson／Artiste` conservent leurs
  caractères lors de la réservation du nom. Sous Linux, le gestionnaire de
  fichiers peut masquer un fichier dont le nom commence par un point.
- Si un fichier partiel ou un sous-titre apparaît ou change avant le début
  du transfert natif, la dernière vérification peut arrêter le téléchargement.
  Examinez les fichiers existants avant de réessayer.
- Les téléchargements natifs interrompus ne reprennent que si le site et les
  preuves d'appartenance enregistrées le permettent. Après confirmation de l'arrêt,
  l'annulation des transferts aria2 gérés par le moteur et des sessions réseau
  isolées supprime les partiels ; la demande suivante recommence à zéro.
- Si le contrôle du stockage ne fournit pas de réponse valide, le téléchargement
  s’arrête avant le choix de l’espace de travail. Vérifiez que la destination
  est accessible puis réessayez.
- Une destination réseau peut nécessiter un **espace disque local privé**, capable
  de contenir les pistes et les médias assemblés/remuxés, en plus de l'espace de
  destination. Un stockage non pris en charge est refusé. Si le transfert final
  réussit mais que le moteur ne peut pas identifier le fichier, consultez
  l'espace de travail indiqué dans le journal. Son contenu reste à valider
  et ne sera pas publié automatiquement. Si la copie échoue ou
  reste incertaine, inspectez la source conservée signalée et la destination avant
  de réessayer. L’avertissement `TEMPORARY_PRESERVED` indique qu’un fichier caché
  de la forme `.yt-dlp-publish.*.partial` peut subsister dans la destination.
  Attendez la fin des transferts pour l’inspecter. Ne supprimez aucun fichier
  ou verrou dont vous ignorez la provenance.
  Si le partage crée le lien physique final mais ne parvient pas à supprimer le lien
  temporaire, le téléchargement signale un échec et conserve la source locale,
  même si le nom final est visible.
- Les runtimes vérifiés propres à l'utilisateur sont mis à jour par défaut. Un
  échec du contrôle de mise à jour conserve le dernier runtime vérifié.
  [Réglages et récupération des runtimes](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/blob/main/ARCHITECTURE.md#managed-runtimes-and-persistent-state).

Emplacements par défaut (les personnalisations XDG sont prises en charge) :

| Données | Emplacement |
| --- | --- |
| Préférences | `~/.config/yt-dlp-aria2-downloader/gui.conf` |
| yt-dlp / Deno | `~/.local/share/yt-dlp-aria2-downloader/runtime/` |
| Journaux des exécutions problématiques | `~/.local/state/yt-dlp-aria2-downloader/download-*.log` |

Les journaux des exécutions réussies sont normalement supprimés. Les journaux
conservés sont privés, expurgés des URL, limités à 8 Mio et supprimés après
15 jours lors de la préparation d'une nouvelle session GUI.
Si la fenêtre de fin tarde à répondre ou ne peut pas s’ouvrir après
l’enregistrement du fichier, celui-ci reste dans le dossier de destination.
L’interface peut conserver un journal pour cette erreur d’affichage.
Pendant la découverte des métadonnées et les téléchargements, stderr de yt-dlp
est remplacé par des diagnostics contrôlés : URL non prise en charge, certaines
erreurs HTTP, format indisponible ou avis générique de confidentialité. Ces
catégories rapportent ce que yt-dlp signale ; elles n'authentifient pas une réponse
du serveur. Le texte externe libre n'est pas retransmis et les diagnostics excessifs sont
limités. La phase d'échec, le statut de sortie et **View log** restent disponibles ;
les résultats structurés et la progression sont inchangés. Les titres et
chemins locaux peuvent rester personnels : relisez les journaux avant de les
partager. Ne partagez jamais de cookies, d'en-têtes ou de plans de transfert
privés. Ne supprimez pas récursivement d'anciens dossiers temporaires sur la
seule ressemblance de leurs noms.

## Dépannage essentiel

Utilisez **View log** lorsqu'une fenêtre d'erreur le propose ; sinon, suivez son
message. Indiquez la version de l'application et l'identifiant du diagnostic
lorsque vous signalez un problème.

| Problème | Première vérification |
| --- | --- |
| Le dossier ne s’ouvre pas après un clic sur **Open folder** | Votre fichier a été enregistré. Dans votre gestionnaire de fichiers, ouvrez le dossier de destination choisi. Le bouton nécessite `xdg-open` du paquet `xdg-utils` et un gestionnaire de fichiers configuré. |
| Dépendance manquante | Prérequis système et version de l'outil signalé ; sous Fedora, utilisez le bootstrap avec le FFmpeg complet de RPM Fusion. |
| YouTube HLS indisponible | Connexion Firefox, profil sélectionné et disponibilité actuelle pour cette session. |
| `HLS_LIVE_UNSAFE` | Le HLS en direct ou incertain est refusé avant le transfert du média. Utilisez un enregistrement à la demande validé ; changer les cookies ne contourne pas cette protection. |
| `TRANSPORT_UNSAFE` / `YTDLP_FFMPEG_REFUSED` | Un programme externe aurait besoin de l'URL privée. Choisissez la vidéo complète, un autre format ou une autre source. |
| `PUB_UNCERTAIN` à l’étape `result-record` | L’auxiliaire n’a pas pu transmettre le chemin du fichier enregistré. Gardez la copie locale et vérifiez la destination avant de réessayer, même si le message mentionne `ENOSPC`. |
| `ENOSPC` / `EDQUOT` | Espace libre et quota sur l'espace local de travail et la destination. |
| `cannot write help` de `private-aria2-plan.py` | L’auxiliaire n’a pas pu écrire son aide (code 70). Vérifiez le fichier de sortie ou le tube, ou relancez `--help` dans un terminal. |
| `PRIVATE_STORAGE` après création | Si le journal indique que l’identité du fichier n’a pas pu être confirmée, un fichier privé vide peut subsister. Vérifiez le stockage local avant de réessayer. |
| Erreur d'accès ou de montage | Permissions, disponibilité du montage et identifiants ; préservez les permissions privées de l'espace de travail. |
| Fichier existant ou média réservé | Conservez le fichier. Si un autre téléchargement est en cours, attendez son arrêt. Si l’enregistrement de l’état échoue, ce média peut rester réservé dans ce dossier (code 75), même sans fichier `.part`. La reprise peut échouer. Consultez le journal. Si aucun transfert n’est actif, vous pouvez choisir un autre dossier. Ne supprimez jamais les verrous pour contourner un refus. |
| `probe-timeout` | FFprobe ou le processus de vérification des pistes a pu dépasser le délai ou s’arrêter prématurément. Vérifiez l’emplacement indiqué pour le média et l’espace disponible avant de réessayer. |
| Vérification des pistes impossible | Consultez le diagnostic précédent. La sonde a pu s’arrêter avant de comparer les pistes. Aucun fichier final n’a été publié. |
| `probe-error` / `probe-tail-error` | Le contrôle n’a pas permis de vérifier le fichier. Vérifiez l’emplacement indiqué pour le média et consultez le diagnostic précédent. Le contrôle peut échouer avant le lancement de la sonde. |
| Échec de la remise en conteneur MKV | Vérifiez le dernier chemin connu de la source. Le code de sortie concerne toute l’étape, y compris le démarrage. |
| `Remux interrupted` | Le moteur a reçu une demande d’arrêt. Vérifiez le dernier chemin connu de la source avant de réessayer. Le code de sortie est celui du moteur. |
| Validation ou copie incertaine | Lisez le diagnostic précis. Vérifiez le dernier chemin connu de la source. Si l’emplacement du résultat est incertain, cherchez un MKV renommé dans le même dossier avant de réessayer. |

Pour la récupération du stockage, les limites d'annulation et l'interprétation
des diagnostics, consultez les
[détails du moteur](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/blob/main/ARCHITECTURE.md#engine-pipeline)
et les [limites de qualification réseau](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/blob/main/TESTING.md#network-destination-regression-and-opt-in-cifs-qualification).

<details>
<summary>Récupération et contrôle des mises à jour des runtimes</summary>

Définissez `YTDLP_ARIA2_MANAGED_RUNTIME_UPDATE=0` pour exiger des runtimes déjà
vérifiés pendant les téléchargements, sans accès réseau pour leur installation
ou leur mise à jour. Les téléchargements de médias restent disponibles. Le canal yt-dlp
par défaut est stable ; `YTDLP_ARIA2_YTDLP_CHANNEL=nightly` active volontairement
les versions nightly.

Le téléchargement lent d’un runtime peut durer jusqu’à 30 minutes par fichier,
mais s’arrête après 30 secondes sans réelle progression. Définissez
`YTDLP_ARIA2_RUNTIME_MAX_TIME_SECONDS` entre 10 et 1800 pour accorder moins de temps.

Lors de l’installation de yt-dlp, le gestionnaire contrôle la sortie de
GnuPG à l’import de la clé et à la vérification de la signature.
L’installation s’arrête si une commande échoue, si sa sortie dépasse
262 144 octets ou contient un octet nul, ou si le lecteur attend encore
six secondes après le délai de validation.

Depuis un dossier ZIP/Git, téléchargez et préparez explicitement les runtimes manquants avec :

```bash
./src/runtime-manager.sh ensure
```

Si le gestionnaire obtient le verrou de mise à jour sans pouvoir le vérifier,
il s’arrête avec le code 73. Vérifiez l’accès au dossier des runtimes avant de
réessayer. Laissez le fichier de verrouillage en place.

Si la récupération automatique ne parvient pas à lire un lien de version,
elle fait un second essai tant que le lien existe. Si la lecture échoue
encore, vérifiez l’accès au répertoire des programmes et lancez
`./src/runtime-manager.sh versions` avant de réessayer. Une nouvelle version
peut déjà être active.

Après un redémarrage du système, `ensure` ou `update` peut supprimer d’anciennes
versions de yt-dlp et Deno sur les stockages locaux pris en charge. Les deux
liens actifs doivent être inchangés depuis un démarrage antérieur. Le gestionnaire
conserve les versions courante et précédente, les installations sans marqueur
et les fichiers dont l’identité ou le contenu a changé. Il n’y a pas de plafond
fixe d’espace disque.

Si une version précédente vérifiée est disponible, réactivez celle du composant concerné :

```bash
./src/runtime-manager.sh rollback yt-dlp
./src/runtime-manager.sh rollback deno
```

Si le gestionnaire ne peut pas utiliser le lien `previous`, consultez le message
qui précède. Un fichier ordinaire à cet emplacement empêche le retour à la
version précédente. Laissez ce fichier en place et vérifiez la version active
avec `./src/runtime-manager.sh versions`.

Après un retour réussi, les mises à jour du canal quitté ignorent les versions
antérieures ou égales à celle que vous avez quittée. Vous pouvez changer de
canal yt-dlp. Si vous revenez au canal initial tant que cette limite s’applique,
la version de l’autre canal peut rester active jusqu’à la publication d’une
version plus récente sur le canal sélectionné.
Si la validation de la version active échoue, même en cas
de dépassement du délai d’une sonde, la récupération automatique peut
rétablir la version quittée. Si un autre processus maintient la sortie de
la sonde ouverte, le lecteur cesse d’attendre six secondes après le délai
prévu pour la sonde et la vérification échoue.
Si vous annulez une vérification, le gestionnaire conserve le code
d’interruption. Si le lecteur de sortie reçoit le même code, le gestionnaire
n’affiche pas d’erreur de capture supplémentaire.
Relancer la commande sélectionne la version précédente vérifiée,
qui peut avoir changé depuis une mise à jour. En cas d’erreur, vérifiez la
version active avec `./src/runtime-manager.sh versions` avant de réessayer.
La bascule a peut-être déjà eu lieu.

Si le gestionnaire ne peut pas déterminer si une version précédente existe,
la récupération automatique s’arrête avant de demander une nouvelle installation.
Si la version précédente échoue à la validation, la récupération peut se
poursuivre avec une nouvelle installation. Attendez le résultat final avant
de réessayer.
Si l’activation d’une version vérifiée échoue, le gestionnaire peut réessayer
avec le fichier local. Il ne téléchargera plus cette même version au cours
de la commande. Si la récupération échoue, relancez `./src/runtime-manager.sh ensure`.
Une nouvelle commande peut télécharger un runtime absent ou invalide.

</details>

## Désinstallation

Fedora :

```bash
sudo dnf remove yt-dlp-aria2-downloader-gui
```

La désinstallation finale du RPM tente de nettoyer les runtimes gérés vérifiés
et les anciens fichiers utilisateur reconnus. Les mises à niveau les préservent.
Le nettoyage automatique concerne uniquement les comptes énumérés par le
système. Si la recherche échoue ou dépasse le délai, il émet un avertissement
et traite les comptes locaux disponibles. Il ignore sans avertissement les
répertoires personnels absents ou appartenant à un autre compte. Les échecs
de nettoyage restent signalés.
Si un chemin personnalisé et le chemin par défaut désignent le même
répertoire de données, le nettoyage du répertoire par défaut s’applique.
Le nettoyage des paquets conserve les liens des lanceurs portables.

Pour un lanceur installé depuis une archive ZIP portable ou un checkout Git, exécutez depuis son dossier source :

```bash
./src/install-gui.sh uninstall
```

L’installateur portable doit pouvoir lire et traverser chaque dossier parent.
En cas de refus `EACCES`, vérifiez l’accès au chemin indiqué. L’installateur
précise quel dossier il n’a pas pu inspecter ou quel lien il n’a pas pu
publier. Pour l’entrée de bureau et l’icône, il indique si l’échec a eu
lieu lors de la préparation du fichier ou de sa publication. Le code
`ENOSPC` signale un manque de place sur le système de fichiers. Si l’installateur
ne peut pas confirmer un chemin lors d’une seconde vérification, consultez
la cause indiquée avant de réessayer.

Si un fichier ordinaire ou un dossier occupe la place du lien `launch`,
l’installation et la désinstallation s’arrêtent avant de modifier les droits
du dossier du lanceur ou de nettoyer les anciens fichiers temporaires.
Vérifiez cet élément avant de réessayer.

Si un signal interrompt `desktop-file-validate`, l’installateur indique
le numéro du signal et conserve le lanceur précédent. Réessayez lorsque
le validateur peut terminer son travail.

L’installateur exige un chemin de données absolu. Vérifiez `XDG_DATA_HOME`
si cette variable est définie et non vide. Sinon, vérifiez `HOME`, qui
détermine le chemin par défaut.

Conservez une copie de toute entrée `yt-dlp-aria2-downloader.desktop`
personnalisée dans `$XDG_DATA_HOME/applications` (par défaut
`~/.local/share/applications`). L’installateur portable remplace cette
entrée à l’installation et la retire à la désinstallation.
Si le lanceur est incomplet, la désinstallation ne retire que les éléments
qu’elle a pu sauvegarder. Une erreur de sauvegarde arrête le retrait.

Après une interruption ou un avertissement sur la restauration, vérifiez
les fichiers installés. La modification ou son annulation peut déjà être
terminée. Recherchez les fichiers cachés `.*.recovery.*.backup` à côté de l’entrée de
bureau, de l’icône ou du lien de lancement. Les exécutions suivantes de
l’installateur conservent ces copies pour une récupération manuelle.
Un avertissement de nettoyage de la sauvegarde signifie qu’un second nom
peut subsister même si le fichier d’origine est en place. Vérifiez le fichier
installé avant de restaurer une copie.

## Documentation complémentaire

- [Architecture et frontières de sécurité](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/blob/main/ARCHITECTURE.md)
- [Inventaire des fichiers](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/blob/main/REPOSITORY_FILES.md) · [Style Bash](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/blob/main/SHELL_STYLE.md) · [Style Rust](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/blob/main/RUST_STYLE.md)
- [Application](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/tree/main/src) · [Tests](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/tree/main/tests) · [Outils de revue](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/tree/main/scripts/review) · [Préparation des versions](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/tree/main/scripts/release)
- [Tests et qualification](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/blob/main/TESTING.md)
- [Cohérence des versions et préparation des releases](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/blob/main/TESTING.md#version-coherence-and-release-preparation)
- [Démarrage de Codex et routage des tâches](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/blob/main/TESTING.md#codex-session-setup-and-task-routing)
- [Historique des changements](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/blob/main/CHANGELOG.md)

<details>
<summary>Mainteneurs : reprise manuelle d'une release</summary>

Les commits et fusions de PR ordinaires n'exigent pas de changement de version.
La préparation et la publication d'une release sont des opérations distinctes,
explicitement autorisées. Uniquement après la création du tag signé et la réussite
du [preflight de release](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/blob/main/TESTING.md#release-maintainer-preflight),
la reprise manuelle utilise le tag exact :

```bash
gh workflow run release.yml \
  --ref v2.4.8 \
  -f tag=v2.4.8 \
  -R OscarFrog/yt-dlp-aria2-downloader-gui
```

Un tag publié et ses assets ne doivent jamais servir à distribuer un contenu différent.

</details>

## Communauté

- Questions et aide à l'utilisation : [GitHub Discussions](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/discussions).
- Signaler un [bug](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/issues/new?template=bug-report.yml) ou proposer une [fonctionnalité](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/issues/new?template=feature-request.yml).
- Contribuer au code ou à la documentation : [guide de contribution](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/blob/main/CONTRIBUTING.md).
- Vulnérabilité suspectée : [signaler en privé](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/security/advisories/new) selon la [politique de sécurité](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/blob/main/SECURITY.md).

Utilisez ce logiciel uniquement pour les contenus que vous êtes autorisé à
télécharger. Les restrictions des sites et leur disponibilité upstream peuvent
évoluer. Distribué sous [licence MIT](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/blob/main/LICENSE).
