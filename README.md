# Wizarr
<br></br>
<p align="center">

<img src="./app/static/wizarr-logo.png" height="200">
  <p></p>
</p>
<br></br>

[![GitHub last commit](https://img.shields.io/github/release-date/wizarrrr/wizarr?style=for-the-badge&logo=github)](https://github.com/wizarrrr/wizarr)
[![GitHub last release](https://img.shields.io/github/v/release/wizarrrr/wizarr?style=for-the-badge&logo=github)](https://github.com/wizarrrr/wizarr)
[![GitHub Repo stars](https://img.shields.io/github/stars/wizarrrr/wizarr?style=for-the-badge&logo=github)](https://github.com/wizarrrr/wizarr)
[![Discord](https://img.shields.io/discord/1020742926856372224?style=for-the-badge&logo=discord)](https://discord.gg/NYxwcjCK9x)


---

Wizarr is a self-hosted invitation and user management system for Plex, Jellyfin, Emby, Audiobookshelf, Komga, Kavita, RomM and Drop.  
Create an invite link and share it. Wizarr creates the account on your media server, then a short wizard shows your guest how to install the apps, request media and more.

**The problem**: To invite friends and family to your media server, you do many manual steps. Your guests do not know what to do next.

**The solution**: You send one link. Wizarr creates the account and guides the guest through the setup.

---

## ✨ Major Features

- Invitations that create the account on Plex, Jellyfin, Emby, Audiobookshelf, Komga, Kavita, RomM and Drop
- One invitation for one or more servers, with limits: link expiry, access duration, libraries, single or unlimited use
- Navidrome: server connection, Now Playing and the recently-added widget (invitations are not available yet)
- First-run setup wizard: admin account, media server, libraries and first invitation
- Home with "Needs you": offline servers, access that ends soon, invitations without use and available updates
- People: users and invitations together, and one page for each person
- Guest wizard: steps before and after the invitation, written in Markdown, with bundles, widgets and presets (Discord, Seerr)
- Request system connections: Seerr (Overseerr/Jellyseerr), Ombi and Audiobookrequest
- Admin sign-in with password and passkeys (a passkey is the second factor), multiple admin accounts, LDAP, Cloudflare Access, or your own auth proxy (`DISABLE_BUILTIN_AUTH`)
- Notifications: Discord, ntfy, Apprise, Telegram and Pushover
- Activity: Now Playing and watch history
- REST API with API keys
- Light and dark themes, 25 community translations

---

## 🚀 Getting Started

Check out our documentation for how to install and run Wizarr:

📚 https://docs.wizarr.dev/getting-started/installation

## 🔧 API Documentation

Wizarr has a REST API for automation and integration, with OpenAPI/Swagger documentation:

📖 **Interactive API Documentation**: `http://your-wizarr-instance/api/docs/`  
📋 **OpenAPI Specification**: `http://your-wizarr-instance/api/swagger.json`

---

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./screenshots/home-dark.webp">
    <img src="./screenshots/home-light.webp" alt="Wizarr Home: the 'Needs you' list and Now Playing" width="100%">
  </picture>
</p>
<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./screenshots/people-dark.webp">
    <img src="./screenshots/people-light.webp" alt="People: users and invitations in one list" width="49%">
  </picture>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./screenshots/person-dark.webp">
    <img src="./screenshots/person-light.webp" alt="The page of one person: accounts, libraries, expiry and recent activity" width="49%">
  </picture>
</p>
<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./screenshots/create-invitation-dark.webp">
    <img src="./screenshots/create-invitation-light.webp" alt="The create-invitation panel with its live preview" width="49%">
  </picture>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./screenshots/invite-page-dark.webp">
    <img src="./screenshots/invite-page-light.webp" alt="The invite page that a guest sees, for a Plex and Jellyfin invitation" width="49%">
  </picture>
</p>
<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./screenshots/servers-dark.webp">
    <img src="./screenshots/servers-light.webp" alt="Servers: three media servers with their connection status and libraries" width="49%">
  </picture>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./screenshots/settings-dark.webp">
    <img src="./screenshots/settings-light.webp" alt="Settings" width="49%">
  </picture>
</p>
<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./screenshots/setup-wizard-dark.webp">
    <img src="./screenshots/setup-wizard-light.webp" alt="First-run setup wizard, step 2: connect your media server" width="49%">
  </picture>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./screenshots/welcome-dark.webp">
    <img src="./screenshots/welcome-light.webp" alt="The 'Welcome to the new Wizarr' dialog" width="49%">
  </picture>
</p>
<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./screenshots/wizard-phone-dark.webp">
    <img src="./screenshots/wizard-phone-light.webp" alt="A wizard step on a phone: download the Jellyfin apps" width="260">
  </picture>
</p>

<p align="center"><sub>Posters in the screenshots: Blender open movies, Blender Foundation and Blender Studio, <a href="https://creativecommons.org/licenses/by/3.0/">CC BY 3.0</a> and <a href="https://creativecommons.org/licenses/by/4.0/">CC BY 4.0</a>, from Wikimedia Commons (<a href="https://commons.wikimedia.org/wiki/File:Big_buck_bunny_poster_big.jpg">Big Buck Bunny</a>, <a href="https://commons.wikimedia.org/wiki/File:Charge-movie_poster.jpg">Charge</a>, <a href="https://commons.wikimedia.org/wiki/File:Coffee_Run-movie_poster.png">Coffee Run</a>, <a href="https://commons.wikimedia.org/wiki/File:CosmosLaundromatPoster.jpg">Cosmos Laundromat</a>, <a href="https://commons.wikimedia.org/wiki/File:Cosmos_Laundromat_Victor_Poster.jpg">Cosmos Laundromat (Victor)</a>, <a href="https://commons.wikimedia.org/wiki/File:ElephantsDreamPoster.jpg">Elephants Dream</a>, <a href="https://commons.wikimedia.org/wiki/File:Sintel_poster.jpg">Sintel</a>, <a href="https://commons.wikimedia.org/wiki/File:Spring2019PillarPosterBlender.jpg">Spring</a>, <a href="https://commons.wikimedia.org/wiki/File:Sprite_Fright-movie_poster.jpg">Sprite Fright</a>, <a href="https://commons.wikimedia.org/wiki/File:The_Daily_Dweebs-movie_poster.png">The Daily Dweebs</a>, <a href="https://commons.wikimedia.org/wiki/File:Tos-poster.png">Tears of Steel</a>). All people and servers are fictional.</sub></p>

---

## Sponsorship
Thank you to our sponsor for supporting Wizarr development!

<a href="https://elfhosted.com">
  <img src="https://store.elfhosted.com/wp-content/uploads/2024/11/logo.svg" height="50" alt="Elfhosted" />
</a>
<a href="https://www.kwickflix.tv">
  <img src=".github/sponsors/kwickflix.tv.png" height="50" alt="kwickflix.tv" />
</a>


---

## 🌍 Translations

We use Weblate to make Wizarr accessible in many languages.  
Want to help translate? Click below!

<a href="https://hosted.weblate.org/engage/wizarr/">
<img src="https://hosted.weblate.org/widget/wizarr/wizarr-universal/287x66-grey.png" alt="Translation status" />
</a>

---

## ❤️ Thank You

A big thank you to these amazing contributors who’ve helped build and maintain this project:

<a href="https://github.com/wizarrrr/wizarr/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=wizarrrr/wizarr" />
</a>
