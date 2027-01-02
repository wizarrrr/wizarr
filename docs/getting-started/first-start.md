# First Start

When you open a new Wizarr instance for the first time, the setup wizard opens at `/setup/`. It has five steps:

1. **Admin account**: create the account of the first administrator. After this step, you are signed in. You can add a passkey now, or later in your profile. Passkeys need HTTPS (see [Reverse Proxy](reverse-proxy.md#passkeys)).
2. **Connect your media server**: choose the server type and type its address and its API key. For Plex, click **Sign in with Plex** to get the token, or paste a token (see [Obtain a Plex token](../plex/obtain-a-plex-token.md)). Click **Test Connection** to make sure that Wizarr can connect to the server. The public address (the external URL) is optional and must start with `http://` or `https://`.
3. **Libraries**: choose the libraries that new invitations give.
4. **First invitation**: choose when the link expires and if more than one person can use it. Then copy the link and send it.
5. **Done**: a summary of the setup. Click **Go to dashboard**.

Between steps 4 and 5, an optional page shows an idea for a paid service, Wizarr Cloud: it is not built yet, Wizarr sends nothing from this page, and **Continue** goes on to step 5.

If you run Wizarr with rootless Podman and the media server is on the same machine, use `http://host.containers.internal:PORT` as the **URL (Internal)**. Replace `PORT` with the port of the media server. In the container, `localhost` is the container itself, not your machine.

You can do steps 2, 3 and 4 later: click **Do this later**. While no media server is connected, the **Needs you** card of the dashboard shows **Finish setup**. It opens the wizard at the first step that is not done.

{% hint style="warning" %}
Until the first admin account exists, any person who opens the instance first can create it. Finish the setup right after the first start, or keep the instance on a private network until then.
{% endhint %}

If all admin accounts are deleted after the setup, the setup wizard does not open again. Use the recovery tool to create an admin account (see [Password and Passkey Recovery](../using-wizarr/password-passkey-recovery.md)).

## If the server does not accept the API key

The setup wizard, **Add Server** and **Edit Server** check the connection. When the server refuses the key, Wizarr shows a message with the status code (401 or 403):

| Message | What to do |
|---|---|
| "The server did not accept the API key" | Check the key. Or create a new key on the server and enter it in the field **API Key**. |
| "The server did not accept the Plex token" | Enter a new token (see [Obtain a Plex token](../plex/obtain-a-plex-token.md)). |
| "The server did not accept the username and password" (RomM) | Enter the **RomM Username** and the **RomM Password** again. |
| "The server did not accept the sign-in as the Navidrome account 'admin'" | Enter the password of this account in the field **API Key** (see [Navidrome](../navidrome/README.md)). |
| "The API key has a character that cannot be sent" | Copy the key again, without a line break. |

Wizarr removes spaces and line breaks at the start and the end of the server address and of the key, so a value that you copied with a space works. The password of a Navidrome account stays exactly as you typed it. If an address or a key was stored with a space before, open the server with **Edit Server** and click **Save** one time.

## Welcome message

A guest who opens an invitation link sees the text "Set up your account to get started." under the title. To show your own text, go to **Settings → General** and fill in **Welcome message**. The preview shows the same text when you create an invitation.

- Use 200 characters or fewer.
- It is plain text. HTML, Markdown and variables have no effect. Line breaks stay.
- Leave the field empty to show the default text again. Wizarr does not translate your own text.

## Name on the Plex sign-in page

A guest of a Plex server signs in on a page of Plex. That page shows the **Display Name** of **Settings → General** when you changed it, or "Wizarr". Plex removes emoji from the name.

## Email on the join form

By default, a guest must give an email to create an account. To change this, go to **Settings → General** and set **Email on the join form**:

| Value | What the guest sees |
|---|---|
| **Required** | The email field. The guest must fill it. |
| **Optional** | The email field. The guest can leave it empty. |
| **Hidden** | No email field. |

- Komga and Drop refuse an account without an email. If the invitation includes one of them, the email is always required.
- Wizarr uses the email to match the accounts of one person. Without an email, it links only the accounts that the guest creates in one join. You can link other accounts yourself in **People**.
- Plex gives the email of the Plex account, so this setting does not change invitations that start with a Plex sign-in.
