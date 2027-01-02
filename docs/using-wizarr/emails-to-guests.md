# Emails to Guests

Wizarr can send an email to a guest when one of these things happens:

* **The account is active.** The guest used an invitation. The email has the name of each server, and a link to each server that has an external address.
* **The access expired.** The end date of the guest passed, and Wizarr disabled or deleted the account.
* **The account is deleted.** You deleted the account in Wizarr, and the media server confirmed the delete.

A guest with more than one server gets one email with all servers. A guest without an email address gets nothing. **Remove from Wizarr only** sends no email. The emails are off until you turn them on.

## Set it up

You need a mail server that sends the emails. It can be the server of your email provider, or a server of your own.

1. Open **Settings** > **Mailing**.
2. Fill in the server, for example:

   | Field | Example |
   | --- | --- |
   | **SMTP Host** | `smtp.example.com` |
   | **SMTP Port** | `587` |
   | **SMTP Username** | `wizarr@example.com` |
   | **SMTP Password** | the password of this mailbox |
   | **Use STARTTLS** | on |
   | **Use SSL/TLS** | off |
   | **Sender Email Address** | `wizarr@example.com` |
   | **Sender Name** | `My media servers` |

   For port `465`, turn **Use STARTTLS** off and **Use SSL/TLS** on.
3. Type your own address under **Test Email**, and select **Send a test email**. You do not have to save first.
4. Turn on **Send emails to guests**, and save.

{% hint style="info" %}
Many providers do not accept your normal password here. Make an **app password** in the settings of your email account, and use that one.
{% endhint %}

## Good to know

* Wizarr keeps the password encrypted in its database and never shows it again. An empty field keeps the saved password. The password belongs to the saved **SMTP Host** and **SMTP Port**: when you change one of them, type the password again. To delete it, select **Remove the saved password**. The key is in `secrets.json`, so a backup needs both files.
* Guests do not wait for the mail server, and an email that fails changes nothing for them. Wizarr does not send it again. **Settings** > **Mailing** shows the last email that failed, and the reason.
* Wizarr waits at most 30 seconds for a connection to the mail server, and at most 30 seconds for each email. When the server does not work, the emails that wait at that moment fail too.
* When you turn the emails off, the emails that still wait do not go out.
* When Wizarr stops, the emails that still wait have less than 2 seconds. The others do not go out, and the log shows how many.
* A guest with a Plex server and other servers gets the email after the password step. A guest who stops before that step gets no email.
* An email shows a username only when it has at most 32 characters, and no space and no dot. A guest can choose this name, so it must not be a message or a link.
* Turn off **Check the certificate** only for a mail server of your own with a self-signed certificate.
