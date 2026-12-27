# Invitations

An invitation is a link that lets a person make an account on your media servers. You choose the servers, the libraries and the duration when you create it.

## Label

**Label** is a note for you, for example "Cousin of Anna". It helps you to find an invitation again, because the code is random. You see it in the list of **People** > **Invitations**, when you delete the invitation, and on the page of each person who used it. Guests never see it.

## Expiration and duration

* **Expiration** is how long the link can be used to join. After that time, the link stops. It changes nothing for the people who joined.
* **Duration** (under **Advanced Options**) is how many days each person keeps access. Then Wizarr deletes or disables the account: see **Expiry Action** in **Settings** > **General**.

## Who can use the link

Open **Advanced Options** when you create an invitation, and choose one of these values:

* **One person**: the link stops after one person has used it. This is the default.
* **A number of people**: the link stops when all places are used. Choose a number from 2 to 1000. For example, give a friend one link that is good for 5 people.
* **Unlimited**: the link works until it expires or until you delete it.

You cannot change this choice later. Delete the invitation and create a new one.

## Who used an invitation

The list in **People** > **Invitations** shows the name of each person who used an invitation. A name opens the page of that person. A person with an account on more than one server is one name. When there are more than five names, use the button with the number, for example **+7**, to see all of them.

## A name and a message for the guest

Under **Advanced Options**, you can write the **Name of the guest** and a **Message for the guest**. The wizard shows them where a step has the variables `{{ guest_name }}` and `{{ guest_message }}`. See [Variables of the invitation](customise-steps.md#variables-of-the-invitation).

Everybody who has the link can read the name and the message. When many people use the link, all of them see the same name.

## Defaults for new invitations

In **Settings** > **General** > **Invitation defaults**, you choose the values that a new invitation starts with: the expiration, the duration, and who can use the link. You can change them for each invitation. The defaults have no effect on the [API](../API.md).

## An invitation for a number of people

The list also shows how many places are used, for example "2 of 5 used".

* **One person takes one place**, also when the invitation has more than one server.
* **A place stays used.** When you delete a guest, or when the access of a guest ends, the place does not become free. Create a new invitation to invite one more person.
* **Each username and each e-mail address can join one time.** The same name or address cannot use the link again, also after you delete the guest. A guest can join without an e-mail address when the join form does not ask for it.
* **Each person has their own duration.** It starts when that person joins.
* **A join that fails takes no place.** When only some of the servers fail, the person keeps the place and can open the link again to finish. They must use the same browser within 7 days, or the same Plex account. Wizarr knows the browser from a cookie.
* **When all places are used**, the link shows the same page as an invitation that has already been used. The page does not show the number.

While a person joins, Wizarr keeps a place for them for a maximum of 10 minutes. When few places are left, another person can see that the invitation is in use, and can try again later.

## Enable a disabled account

When **Expiry Action** is **Disable User**, Wizarr disables an account when its access ends. To give the access back, open the person in **People** and click **Enable account** on the card of the account. Then choose a new expiry date, or select **No expiry date**.

- A person can have more than one disabled account. Each account has its own button and its own expiry date.
- When the media server refuses the request or does not answer, nothing changes in Wizarr. Try again later.
- The button is not there for Kavita and Komga. There, Wizarr removes the library access and cannot give it back.
- Use this button, also when you enabled the account on the media server itself. Wizarr does not see that change: it shows the account as **Disabled**, and the access does not end any more.

## Remove a person, keep the account

**Delete user** on the page of a person removes the accounts that you select from their media servers. To keep an account on its server, select it and click **Remove from Wizarr only**:

- The person keeps the account, the password and the access.
- Wizarr deletes its own data about the account, also the expiry date: the access does not end any more.
- The user sync does not add the account again. To get it back, open **Servers** and click **Add to Wizarr again** on the card of the server. This adds all accounts of this server that you removed this way. Their old expiry dates and notes do not come back.
- On Plex, the account also comes back when the person joins with a new invitation. On the other servers, the name of the account is in use, so the person cannot join again with that name.
- When the person is an [LDAP user](ldap-authentication.md), Wizarr does not delete the directory user while an account is removed this way, because the account can need it to sign in. When nobody needs the directory user any more, delete it in your directory.

This is for accounts that Wizarr does not have to manage, for example when a second Wizarr manages the same server and takes over a person.
