---
description: Connect Navidrome and invite users to it
---

# Navidrome

Wizarr creates, changes and deletes Navidrome users, and applies the libraries of an invitation.

## Connect the server

1. Open **Servers** and add a server of the type **Navidrome**.
2. Enter the address of Navidrome, for example `http://192.168.1.10:4533`.
3. In the field **API Key**, enter the password of the Navidrome account `admin`.

Wizarr signs in as the account with the username `admin`. This account must be an administrator. Navidrome has no API keys, so Wizarr keeps the password of this account.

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
- **Libraries** (Navidrome 0.58.0 or later): the user gets the libraries that you select in the invitation. If you select no library, the user gets all libraries that are enabled in Wizarr. If Wizarr cannot set the libraries, it deletes the new account and the invitation shows an error.
- **Navidrome before 0.58.0**: these versions have one library, and each user gets it.
- **Downloads**: Navidrome has no download setting for each user. The Navidrome option `EnableDownloads` applies to all users. Wizarr does not show a download switch for Navidrome.
- **Expiry**: Navidrome cannot disable a user. When the access of a user ends, Wizarr deletes the Navidrome account.

Wizarr never changes or deletes an administrator of Navidrome. This includes the account `admin` that it signs in with. When the access of an administrator ends in Wizarr, the account stays, and the log of Wizarr says so.

## Tested versions

Invitations are tested with Navidrome 0.57.0, 0.58.0 and 0.65.0.

## Troubleshooting

| Message | Cause |
| --- | --- |
| "Navidrome refused the password" | The password in Wizarr is not the password of the Navidrome account `admin`. |
| "Navidrome answers on /rest, but Wizarr could not sign in on /auth/login" | A reverse proxy does not pass `/auth/login` and `/api`. |
| "too many logins from this address" (in the log) | Navidrome allows 5 logins in 20 seconds from one address (`AuthRequestLimit`). Wizarr keeps its sign-in, so this occurs only when a different client at the same address makes many logins. Try again after one minute. |
