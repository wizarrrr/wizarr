---
description: Connect Calibre-Web NextGen and invite readers to it
---

# Calibre-Web NextGen

Wizarr creates, lists, updates and deletes reader accounts on **Calibre-Web NextGen (CWNG)** with a scoped service token.

This works with **CWNG v4.1.87 or later**. Upstream Calibre-Web and Calibre-Web-Automated have no user-provisioning API, so Wizarr cannot manage those servers.

## Connect the server

1. In CWNG, sign in as an administrator and open **Admin**.
2. Under **Service tokens**, create a token (for example labelled `Wizarr`). Copy it. It starts with `cwng_st_` and is shown only once.
3. In Wizarr, open **Servers** and add a server of the type **Calibre-Web NextGen**.
4. Enter the address of CWNG, for example `http://192.168.1.10:8083`.
5. In the field **API Key**, paste the service token.

The token can only manage ordinary reader accounts. It cannot see or change Guest, or accounts with the admin, upload, edit, delete books, or auto-approve roles, and it cannot grant those roles.

If a guest later gets upload, edit, delete or admin rights in CWNG, the token can no longer see that account. Wizarr keeps the guest and the expiry date, and Home shows a **Needs you** item. A delete then answers 404, so expiry also keeps the guest. Check CWNG. If the guest should leave, delete the account in CWNG, delete the guest in **People**, and then select **Remove from Wizarr only**.

## Invitations

- **Account**: the invited user gets a CWNG account with the username, password and email from the invitation form. CWNG accepts an account without an email, so the setting **Email on the join form** applies.
- **Password rules**: a new CWNG refuses a password without a special character. For an invitation with CWNG, the form asks for one too, before Wizarr makes the first account. A special character is not a letter, not a space and not a digit: `!`, `-` and `_` are special, `é` is not.
- **Stricter rules**: you can set stricter password rules in CWNG, for example a longer minimum. Wizarr does not know them. When CWNG refuses the password, the guest sees the reason. If another server of the same invitation made an account, the guest continues without the CWNG account, and can open the link again to try once more.
- **Reading**: Wizarr always grants the viewer role. A fresh CWNG install otherwise gives a new user no rights, not even reading.
- **Downloads**: the invitation **Allow Downloads** switch maps to the CWNG `download` role.
- **Libraries**: CWNG has no library mapping for a service token. Every reader sees the catalog the server already allows.
- **Password reset**: Wizarr sets the new password the user chose. The page of the reset link tells the password rule. When CWNG refuses the password, the page shows the reason, and the user can use the link again.
- **Expiry**: CWNG cannot disable an account. When access ends, Wizarr deletes the reader account.

## Paths that Wizarr needs

| Path | Used for |
| --- | --- |
| `GET /api/v1/admin/users` | Connection test and user sync |
| `POST /api/v1/admin/users` | Create a reader |
| `POST /api/v1/admin/users/<id>` | Update email, roles or password |
| `POST /api/v1/admin/users/<id>/delete` | Delete a reader |

If a reverse proxy sits between Wizarr and CWNG, it must pass `/api/v1/admin/users`.

## Troubleshooting

| Message | Cause |
| --- | --- |
| "Enter a Calibre-Web NextGen service token" | The API key is not a `cwng_st_` token. |
| "Invalid or revoked Calibre-Web NextGen service token" | The token is wrong, revoked, or from another server. |
| "Calibre-Web NextGen user API not found" | The URL is not CWNG v4.1.87+, or a proxy does not pass `/api/v1`. |
| A guest stays in Wizarr after they leave the CWNG user list | The service token cannot see that account. Check whether CWNG gave them upload, edit, delete or admin rights, or already removed them. |
