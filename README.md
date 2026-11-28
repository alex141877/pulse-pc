# PulsePC

PulsePC suit plusieurs PC Linux depuis Windows et Android avec la même interface. Chaque agent Debian mesure le CPU, la RAM, le stockage et les capteurs disponibles toutes les cinq secondes. Il conserve les 500 derniers changements d'état et expose jusqu’à sept jours de mesures pour les graphiques 1 h, 24 h et 7 j. Les mesures et les événements sont enregistrés sur le PC et partagés entre les clients. La collecte commence à l’installation de l’agent v3.

## Vue d’ensemble et Nœuds

La vue d’ensemble affiche tous les PC suivis. Pour inclure un PC dans la carte Nœuds, coche « Afficher dans Nœuds » dans les paramètres de ce PC. Ce choix est enregistré sur l’appareil qui utilise PulsePC. La carte et ses animations sont visuelles. Le cercle DB représente l’emplacement du futur coordinateur et la carte ne synchronise aucune donnée.

## Debian

Depuis le dossier source, lancer `sudo sh install-debian.sh`. Pour autoriser l'arrêt et le redémarrage lors de la première configuration, ajouter `--enable-power`. Un fichier existant `/etc/pulsepc/actions.json` est conservé. Contrôler que `tailscale serve status` affiche un point d'entrée HTTPS **tailnet only** vers `http://127.0.0.1:8765`. Lance `sudo python3 /opt/pulsepc/pair.py --configure-serve` pour utiliser une adresse privée existante ou créer un accès PulsePC dédié sur le port 9443 s’il est disponible.

Générer le jeton d’appairage sur Debian avec `sudo python3 /opt/pulsepc/pair.py https://debian.example.ts.net`, en utilisant l’adresse réelle de Tailscale Serve. Dans PulsePC, saisir le nom du PC et coller le jeton complet. Sur Windows, saisir aussi l’adresse SSH (par exemple `alex@debian-machine`) si elle diffère de l’adresse proposée par défaut. Le jeton inclut le suivi et le contrôle. Ajouter `--read-only` à la commande pour un jeton réservé au suivi. Les PC déjà ajoutés gardent leur configuration.
Sous Windows, le bouton **Se connecter** lance OpenSSH et exécute `su -` sur Debian. Ouvrir la session SSH avec ses identifiants habituels, puis saisir le mot de passe root dans le terminal. PulsePC lance `tailscale up` au démarrage de Windows si Tailscale est installé à l'emplacement habituel. Sous Android, connecter Tailscale à la même tailnet avant d'ouvrir PulsePC.

### Wake-on-LAN

Configurer le réveil dans le BIOS et la carte réseau. Dans `/etc/pulsepc/actions.json` de l'agent relais, indiquer la cible avec un nom, son adresse MAC et son adresse de diffusion sur le LAN. Par exemple :

```json
{"power":true,"wake":{"pc-bureau":{"mac":"00:11:22:33:44:55","broadcast":"192.168.1.255"}}}
```

Le relais doit rester allumé sur le même réseau physique que la machine à réveiller. Ajouter le relais dans PulsePC avec son jeton de commande. Dans les paramètres du PC cible, sélectionner ce relais et saisir `pc-bureau`.

### Programmes pilotables

Chaque PC démarre avec une liste vide. Dans **Tableau de bord → Programmes**, **Ajouter un programme** accepte un service systemd ou un conteneur Docker. Indique le nom local, par exemple `mon-service.service` ou `mon-conteneur`. Un jeton de commande est requis pour modifier la liste ou basculer l’état.

**Exporter** produit un fichier JSON avec les programmes cochés. Sur l’autre PC, **Importer** permet de les vérifier et de sélectionner ceux à ajouter. Les entrées déjà présentes sont décochées au départ. Les jetons et les scripts restent sur leurs machines.

#### Commandes et dossiers personnalisés

Pour utiliser des commandes spécifiques, définis les profils dans `/etc/pulsepc/program-commands.json`, fichier réservé à l’administrateur Debian. Un profil associe une action (`start`, `stop` ou `status`), une liste d’arguments `argv` dont le premier est un chemin absolu, un dossier de travail `cwd` et un utilisateur local sans privilège root. Le profil d’état doit être en lecture seule et retourner 0 pour ON ou 1 pour OFF.

```json
{
  "mon-app-on": {
    "name": "Démarrer mon application",
    "operation": "start",
    "argv": ["/opt/mon-app/start.sh"],
    "cwd": "/opt/mon-app",
    "user": "mon-utilisateur"
  }
}
```

Crée également les profils `stop` et `status`, puis sélectionne les trois profils dans les **Options avancées**. Sur un autre Debian, les mêmes identifiants peuvent pointer vers ses propres scripts et dossiers. Un profil absent rend l’entrée indisponible.

Le fichier `/etc/pulsepc/programs.json` sert de liste initiale. Dès la première modification depuis PulsePC, la liste est enregistrée dans le répertoire d’état de l’agent.
Sur un PC où Tailscale Serve est configuré, `sudo python3 /opt/pulsepc/pair.py` retrouve automatiquement l’adresse HTTPS privée.

La charge système et le GPU ont leurs propres graphiques. La courbe GPU apparaît lorsque le pilote expose son utilisation. Les mesures de ces deux graphiques sont collectées à partir de l’agent v4.

## Builds et mises à jour

- Android avec JDK 17, Gradle 8.9 et SDK 35 : configurer `PULSEPC_KEYSTORE` et `PULSEPC_KEYPASS`, puis lancer `gradle -p android assembleRelease`. Publier l'APK signé sous le nom `PulsePC-Android.apk`. Conserver la même clé de signature à chaque version et incrémenter `versionCode`. L'ancienne APK de débogage peut nécessiter une désinstallation, qui efface notamment la liste locale des PC.
- Windows x64 : copier `index.html`, `app.css`, `app.js`, `manifest.webmanifest` et les icônes PNG dans `desktop/ui`, puis lancer `npm ci` et `npm run dist` depuis `desktop`. L'installateur NSIS et ses métadonnées sont dans `desktop/dist`.
- Pour distribuer une mise à jour, créer une GitHub Release publique taguée `vMAJEUR.MINEUR.CORRECTIF` sur `alex141877/pulse-pc` avec l'APK, l'EXE, `latest.yml` et le fichier `.blockmap` s'il est produit. Windows télécharge la mise à jour et l'installe à la fermeture. Android vérifie les versions au lancement, télécharge automatiquement les APK plus récents et laisse Android confirmer l'installation.

## Coordinateur Debian

Dans Nœuds, clique sur DB, choisis le Debian qui restera allumé et sélectionne une application installée sur au moins deux participants. Chaque client peut sélectionner le même coordinateur pour retrouver les règles partagées. Les priorités commencent à 1 pour la source. Chaque règle cible un seul programme par participant. Les jetons des participants sont conservés dans le répertoire privé du service sur le coordinateur. Désactiver une règle laisse le programme dans son état actuel. Pour changer de coordinateur, retirer les règles sur le précédent, puis les recréer sur le nouveau. Un seul coordinateur doit gérer une application donnée. Désactiver son lancement automatique au démarrage sur les hôtes de secours.

Le coordinateur continue avec le téléphone et le client Windows fermés. Il vérifie l’état du processus avant de démarrer la destination. Une coupure réseau laisse le relais en attente. Pour autoriser un relais hors ligne, installer sur le coordinateur un vérificateur exécutable administré localement sous `/etc/pulsepc/fence/<nom-dns-tailscale-complet>`. Le code de sortie 0 doit confirmer par un dispositif indépendant que l’ancien hôte est isolé et ne pourra pas redémarrer le programme. Une simple absence de ping est insuffisante. En cas de démarrage ambigu, vérifier l’état sur les machines avant de recréer la règle.

Pour afficher le stockage B2, installer rclone sur le coordinateur puis lancer l’assistant dans le terminal Debian. Utiliser une clé limitée au bucket privé dédié à PulsePC. La jauge indique la taille des objets et versions de ce bucket sur un budget de 10 Go.

```sh
sudo apt-get install rclone
sudo python3 /opt/pulsepc/b2_setup.py
```

### Transférer les fichiers d’une application

Configurer B2 sur chaque participant au transfert. Dans `/etc/pulsepc/snapshot-apps.json`, associer l’identifiant local du programme PulsePC (visible dans son export JSON) à un dossier de données dédié, au compte Unix propriétaire et à une clé de sauvegarde commune aux deux PC. Exemple :

```json
{"p-id-local":{"directory":"/srv/pulsepc-data/minecraft/world","user":"minecraft","key":"monde-minecraft"}}
```

Utiliser un dossier réel appartenant au compte de l’application. Son parent doit être accessible en écriture au service PulsePC. Avec le durcissement systemd de l’agent, autoriser ce parent dédié dans une surcharge de pulsepc.service via `ReadWritePaths=/srv/pulsepc-data/minecraft` sous `[Service]`, puis recharger systemd et redémarrer PulsePC. Utiliser Debian avec Python 3.12+ ou un Python disposant du filtre d’extraction tar `data`. Installer le programme et créer son dossier sur le PC de secours. La sauvegarde couvre le contenu de ce dossier. Prévoir de la place pour l’archive dans /var/lib/pulsepc et les données restaurées à côté du dossier cible.

Dans la règle de relais, saisir la clé commune et l’âge maximal accepté. Le coordinateur attend l’arrêt du programme, publie l’archive sous `pulsepc/<clé>/latest.tar.gz`, puis la destination télécharge, extrait et échange son dossier avec les données restaurées avant le démarrage. La restauration remplace le contenu du dossier dédié. Sans clé de sauvegarde, le relais convient aux applications sans données locales ou avec stockage partagé. Configurer dans B2 la rétention de la dernière version. Une panne soudaine nécessite une archive suffisamment récente déjà publiée et la confirmation d’isolement de l’ancienne machine. Pour publier des sauvegardes périodiques entre les relais, ajoute un champ `checkpoint` à l’entrée de chaque participant. Il contient les arguments d’une commande locale approuvée par l’administrateur, par exemple `["/usr/local/libexec/dayz-checkpoint"]`. Le coordinateur lance cette commande selon l’intervalle choisi dans DB. Le script s’exécute sous le compte du service, depuis le dossier de données, et doit produire sur sa sortie standard une archive tar.gz cohérente, contenant des chemins relatifs à ce dossier. Les messages du script vont sur la sortie d’erreur. La commande doit utiliser un mécanisme de capture adapté au serveur et au stockage. Copier des fichiers pendant que le jeu les modifie peut produire une sauvegarde incohérente.

Dans DB, règle l’intervalle de sauvegarde et un âge maximal qui couvre l’intervalle et le temps d’envoi. Attends l’indication « Sauvegarde publiée dans Backblaze ». Une fois l’ancien hôte isolé, le coordinateur peut envoyer la dernière sauvegarde au PC de secours et lancer le service. Le coordinateur doit pouvoir survivre à la perte de l’hôte actif. L’adresse utilisée par les joueurs doit également leur permettre de joindre la machine de secours.

### Coordination partagée entre les PC

Chaque participant peut présenter les règles, effectuer un transfert et coordonner le prochain relais. Les règles et les étapes des transferts sont stockées dans etcd. Les archives restent dans B2. Pour tolérer une panne, configure trois membres etcd répartis sur trois machines indépendantes, ou utilise un cluster etcd redondant déjà disponible. Utilise un cluster réservé à PulsePC, accessible via Tailscale et protégé par des certificats TLS client et serveur.

Crée le même fichier `/etc/pulsepc/cluster.json` (mode 0600, propriétaire root) sur chaque PC PulsePC qui doit coordonner. Utilise le même UUID sur tous les membres et les chemins vers les certificats propres à chaque machine.

```json
{
  "id": "2f53a6d8-6c81-43d8-8f29-3027092b8356",
  "endpoints": ["https://pc1.example.ts.net:2379", "https://pc2.example.ts.net:2379", "https://pc3.example.ts.net:2379"],
  "ca": "/etc/pulsepc/etcd-ca.pem",
  "cert": "/etc/pulsepc/etcd-client.pem",
  "key": "/etc/pulsepc/etcd-client.key"
}
```

Les certificats des endpoints doivent couvrir les noms utilisés dans leurs URL. Sur un PC qui contient déjà des règles locales, retire-les après avoir relevé leur configuration, puis recrée-les une seule fois dans le cluster. Les agents refusent une configuration de cluster en présence de règles locales pour éviter deux décisions concurrentes. Les participants raccordés au cluster doivent garder ce fichier en place tant que des programmes y sont gérés. Configure la compaction automatique d’etcd pour limiter l’historique des révisions.

Dans DB, choisis n’importe quel PC raccordé pour ouvrir la liste partagée. En cas de panne de ce point d’accès, PulsePC essaie les autres nœuds configurés dans l’app et vérifie leur UUID. Coche « Maintenir cette application en marche » pour lancer et surveiller la charge attribuée. Place le PC qui détient les données initiales en premier lors de la création. Après un relais, l’hôte actif devient le propriétaire courant des données. Déploie le même mécanisme de confirmation d’isolement sur tous les coordinateurs. Si etcd perd sa majorité, les agents attendent son retour avant d’envoyer un nouveau transfert ou de démarrer une instance ailleurs.
Si un PC de secours disparaît pendant la restauration ou si sa restauration échoue, le coordinateur essaie un autre participant disponible. Il vérifie à nouveau l’état de l’ancien hôte avant d’envoyer le démarrage.
