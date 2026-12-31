# Authentik Accounts for Guests

Wizarr can send a guest to [Authentik](https://goauthentik.io) to make an account there, before the guest gets the accounts on your media servers.

1. You make the invitation in Wizarr and send the link, as always.
2. The guest opens the link and clicks **Create your account**.
3. Wizarr asks Authentik for a single-use invitation and sends the guest to it.
4. The guest chooses a password in Authentik. If your flow asks for a second factor, the guest sets it up there.
5. Authentik sends the guest back. Wizarr asks Authentik if the invitation was used, and then shows the next step.

Wizarr never sees the Authentik password of the guest, and it cannot read or change your Authentik users.

The accounts on the media servers keep their own passwords.

## Set up Authentik

Make a flow with the designation **Enrollment** and these stages, in this order:

| Stage | Settings |
| --- | --- |
| Prompt | Username, name, email, password and password (repeat). Add a policy that refuses a username that exists. |
| Invitation | **Continue flow without invitation** must be off. |
| User write | Always create new users. Choose the group of your guests here. |
| Authenticator setup (optional) | For example TOTP. |
| User login | |
| Redirect | Mode *Static*. Target: the address that **Settings → Authentik** in Wizarr shows, for example `https://wizarr.example.com/join/authentik`. |

{% hint style="warning" %}
Put the invitation stage **after** the prompt stage. Authentik deletes a single-use invitation when the invitation stage runs. If this stage is first, the guest uses the invitation by opening the page, and cannot come back to it. Wizarr then also takes an opened page for an account.
{% endhint %}

Two more things make the flow safer:

- **Confirm the email address.** Let the user write stage make inactive users, and put an email stage with **Activate pending user on success** after it. Without it a guest can type the address of another person, which is a risk when your apps find accounts by email.
- **Show the form only with an invitation.** Bind an expression policy to the flow that looks for the invitation. Without it anyone can open the form, and see which usernames exist.

Then make a service account for Wizarr with an API token. Give it a role with only these permissions:

- Can view Flow
- Can view Invitation
- Can add Invitation

## Set up Wizarr

Open **Settings → Authentik**, type the address, the token and the slug of the flow, and click **Test Connection**. Then turn on **Enable Authentik** and save.

Each new invitation now has the switch **Authentik account first** under *Advanced Options*. Invitations that you made before do not change.

## Limits

- An invitation for one person gives one Authentik invitation. An invitation for a number of people gives one to each browser, and never more than the number of people. An invitation for any number of people cannot have the switch.
- The Authentik invitation expires with the Wizarr invitation. If that one never expires, after 30 days.
- When you delete a Wizarr invitation, an Authentik invitation that a guest already opened stays until it expires. Delete it in Authentik under **Directory → Invitations** if necessary.
- When you delete a guest in Wizarr, the Authentik account stays.

## Reverse proxy

No new public paths are necessary: `/j` and `/join` are in the list of [Single-Sign-On](single-sign-on-sso.md).
