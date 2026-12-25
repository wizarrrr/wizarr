# Invitations

An invitation is a link that lets a person make an account on your media servers. You choose the servers, the libraries and the duration when you create it.

## Who can use the link

Open **Advanced Options** when you create an invitation, and choose one of these values:

* **One person**: the link stops after one person has used it. This is the default.
* **A number of people**: the link stops when all places are used. Choose a number from 2 to 1000. For example, give a friend one link that is good for 5 people.
* **Unlimited**: the link works until it expires or until you delete it.

You cannot change this choice later. Delete the invitation and create a new one.

## An invitation for a number of people

The list in **People** > **Invitations** shows how many places are used and who joined, for example "2 of 5 used".

* **One person takes one place**, also when the invitation has more than one server.
* **A place stays used.** When you delete a guest, or when the access of a guest ends, the place does not become free. Create a new invitation to invite one more person.
* **Each username and each e-mail address can join one time.** The same name or address cannot use the link again, also after you delete the guest. A guest can join without an e-mail address when the join form does not ask for it.
* **Each person has their own duration.** It starts when that person joins.
* **A join that fails takes no place.** When only some of the servers fail, the person keeps the place and can open the link again to finish. They must use the same browser within 7 days, or the same Plex account. Wizarr knows the browser from a cookie.
* **When all places are used**, the link shows the same page as an invitation that has already been used. The page does not show the number.

While a person joins, Wizarr keeps a place for them for a maximum of 10 minutes. When few places are left, another person can see that the invitation is in use, and can try again later.

## Remove a person, keep the account

**Delete user** on the page of a person removes the accounts that you select from their media servers. To keep an account on its server, select it and click **Remove from Wizarr only**:

- The person keeps the account, the password and the access.
- Wizarr deletes its own data about the account, also the expiry date: the access does not end any more.
- The user sync does not add the account again. It comes back when the person joins with a new invitation, or when you click **Add to Wizarr again** on the card of the server (Settings → Servers).

This is for accounts that Wizarr does not have to manage, for example when a second Wizarr manages the same server and takes over a person.
