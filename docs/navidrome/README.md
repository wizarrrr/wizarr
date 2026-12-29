---
description: Connect Navidrome and invite users to it
---

# Navidrome

Wizarr creates, changes and deletes Navidrome users, and applies the libraries of an invitation.

## Connect the server

1. Open **Servers** and add a server of the type **Navidrome**.
2. Enter the address of Navidrome, for example `http://192.168.1.10:4533`.
3. In the field **API Key**, enter the password of the Navidrome account `admin`.

Wizarr signs in as the account with the username `admin`. This account must be an administrator. Navidrome has no API keys, so Wizarr keeps the password of this account. Wizarr removes spaces at the start and the end, so the password must not start or end with a space.

## Paths that Wizarr needs

Wizarr uses two APIs of Navidrome:

| Path | Used for |
| --- | --- |
| `/rest` | Libraries, Now Playing, recently added albums, cover art (Subsonic API) |
| `/auth/login` and `/api` | Users: list, create, change, delete, and their libraries (native API) |

Navidrome answers `501 Not Implemented` to the user calls of the Subsonic API, so Wizarr cannot manage users through `/rest`. If a reverse proxy is between Wizarr and Navidrome, it must pass `/auth/login` and `/api` too. The connection test tells you when it does not.

## Invitations

- **Account**: the invited user gets a Navidrome account with the username and the password from the invitation form. The account is never an administrator.
- **Username**: Navidrome compares usernames without regard to case. If the username exists, the invited user must choose a different one. Wizarr does not change the existing account.
- **Libraries** (Navidrome 0.58.0 or later): Wizarr sets the libraries of the new user.
  - You select libraries in the invitation: the user gets these libraries.
  - You select no library: the user gets all libraries of this server that are enabled in Wizarr.
  - All libraries of this server are disabled in Wizarr: Wizarr creates no account. The invited user sees a general error, and the log of Wizarr gives the reason. Enable a library, or select libraries in the invitation.
  - Wizarr knows no library of this server (you did not scan the libraries): the user gets the libraries that have "Default for new users" in Navidrome, and the log of Wizarr has a warning. Scan the libraries to prevent this.
  - A library that Navidrome no longer has is ignored. If no library is left, Wizarr creates no account.
  - If Wizarr cannot set the libraries, it deletes the new account and the invitation shows an error.
- **Navidrome before 0.58.0**: these versions have one library, and each user gets it. Wizarr creates no account when this library is disabled in Wizarr.
- **Downloads**: Navidrome has no download setting for each user. The Navidrome option `EnableDownloads` applies to all users. Wizarr does not show a download switch for Navidrome.
- **Rename**: Wizarr stores the id of the Navidrome account, not its username. If you rename a user in Navidrome, the next user sync shows the new name in Wizarr, and the user keeps the expiry date and the notes.
- **Password reset**: open the person in **People** and select **Reset password** to make a link. The user chooses a new password with it. This does not work for an administrator of Navidrome.
- **Expiry**: Navidrome cannot disable a user. When the access of a user ends, Wizarr deletes the Navidrome account.

Wizarr never changes or deletes an administrator of Navidrome. This includes the account `admin` that it signs in with. When the access of an administrator ends in Wizarr, the account stays, and the log of Wizarr says so.

## Tested versions

Invitations are tested with Navidrome 0.57.0, 0.58.0 and 0.65.0.

## Troubleshooting

| Message | Cause |
| --- | --- |
| "Navidrome refused the password" | The password in Wizarr is not the password of the Navidrome account `admin`. |
| "The server did not accept the sign-in as the Navidrome account 'admin'" | The server answers 401 or 403 on `/rest`. The password is wrong, or a reverse proxy asks for its own sign-in. |
| "Navidrome answers on /rest, but Wizarr could not sign in on /auth/login" | A reverse proxy does not pass `/auth/login` and `/api`. |
| "too many logins from this address" (in the log) | Navidrome allows 5 logins in 20 seconds from one address (`AuthRequestLimit`). Each Wizarr process signs in one time and keeps its token, also for the connection check on the Servers page, and signs in again only when Navidrome refuses the token. So Wizarr reaches the limit only with many worker processes that start together, or when other clients use the same address as Wizarr (for example behind one reverse proxy). Try again after one minute, or set `AuthRequestLimit` higher in Navidrome. |
