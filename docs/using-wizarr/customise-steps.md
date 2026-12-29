# Customise The Wizard

Give your new users a personalized onboarding experience with Wizarr's powerful wizard system. Create custom welcome flows that guide users through setting up their media apps, understanding your server, and more.

***

## Overview

Wizarr's wizard system supports multiple approaches for creating and managing onboarding steps:

1. **Database-backed steps** (recommended) - Create and manage steps through the admin interface
2. **Pre-invite and post-invite categories** - Show steps before or after users accept invitations ([Learn more](pre-post-invite-steps.md))
3. **Wizard bundles** - Custom sequences of steps for specific invitation types
4. **Multi-server wizards** - Automatic flows for invitations covering multiple servers
5. **Legacy file-based steps** - Markdown files as fallback (still supported)

***

## 1 · Managing Wizard Steps Through the Admin Interface

### Accessing the Wizard Admin

Navigate to **Settings** → **Wizard** in your Wizarr admin panel to manage wizard steps and bundles.

### Creating Default Steps

Default steps are server-type specific and will be shown to all users invited to that server type.

1. **Click "Default Steps"** in the wizard settings
2. **Click "Create Step"** to add a new step
3. **Select the server type**: `plex`, `jellyfin`, `emby`, `audiobookshelf`, `romm`, `komga`, `kavita`, `navidrome` or `drop`
4. **Write your content** using Markdown

### Step Fields

- **Server Type**: Which media server this step applies to
- **Category**: When to show this step - "Before Invite Acceptance" (pre-invite) or "After Invite Acceptance" (post-invite)
- **Title**: Optional override for the step heading
- **Markdown**: The main content of your step
- **Require Interaction**: When enabled, users must click a link or button in the step before they can proceed to the next step

> **New Feature**: The **Category** field allows you to control whether steps are shown before or after users accept invitations. [Learn more about pre-invite and post-invite steps](pre-post-invite-steps.md).

***

## 2 · Wizard Bundles (Custom Flows)

Wizard bundles allow you to create completely custom onboarding sequences that can be assigned to specific invitations.

### Creating a Bundle

1. **Click "Custom Bundles"** in the wizard settings
2. **Click "Create Bundle"** 
3. **Name your bundle** (e.g., "VIP Onboarding", "Family Setup")
4. **Add a description** (optional)
5. **Create and assign steps** to your bundle

### Bundle Steps

Bundle steps are different from default steps:
- **No server type** - they're not tied to a specific media server
- **Flexible ordering** - drag and drop to reorder steps within the bundle
- **Custom content** - can include any markdown content you want
- **Interaction requirements** - can also be configured to require user interaction

### Assigning Bundles to Invitations

When creating an invitation, you can:
1. **Select a wizard bundle** from the dropdown
2. **Leave it as "Automatic"** to use the default server-type steps

### Sharing a Bundle as a Public Guide

A bundle is private by default: only an invitee with that bundle and an admin can read its steps.

To share a bundle with everyone, edit the bundle and turn on **Public guide**. The bundle list then shows a **Public** badge and a button that copies the link (`/wizard/guide/<id>/0`).

- Everyone who has the link can read the steps, without an invitation and without an account. Do not put private information in a public bundle.
- The help page of the wizard (`/wizard/help`) lists each public guide.
- The link works only when **Protect Wizard Access** (Settings → General) is off. This is the same rule as for the setup guides of the server types.
- Turn the switch off to close the link at once.
- An imported bundle is always private. Turn the switch on again after an import.
- Old links to `/wizard/bundle-preview/<id>/<step>` go to the public guide when the bundle is public. For all other bundles, that address is the preview for admins.

***

## 3 · Multi-Server Wizard Flows

For invitations that cover multiple media servers, Wizarr automatically creates a combined wizard flow.

### How It Works

1. **User accepts invitation** for multiple servers
2. **Wizard automatically combines** steps from each server type
3. **Steps are shown in order** based on server type (alphabetical)
4. **User progresses through** all relevant steps

### Server Types Supported

- **Plex** - Media streaming server
- **Jellyfin** - Open-source media server
- **Emby** - Media server platform
- **Audiobookshelf** - Audiobook and podcast server
- **Romm** - ROM and game library manager
- **Komga** - Comic and manga library server
- **Kavita** - Comic, manga and book server
- **Navidrome** - Music server
- **Drop** - Game distribution platform
- **Calibre-Web NextGen** - eBook library server

***

## 4 · Writing Effective Wizard Steps

### Markdown Syntax

Wizarr supports standard Markdown with some enhancements:

```markdown
# Step Title

Welcome to our **media server**! Here's what you need to know:

## Getting Started

1. Download the app using the button below
2. Sign in with your username and password
3. Start enjoying your content!

[Download App](https://example.com/download){:target="_blank" .btn}
```

### Styling Options

- **Links as buttons**: Add `{.btn}` to make links look like buttons
- **External links**: Add `{:target="_blank"}` to open in new tab
- **Images**: Use standard Markdown syntax with optional classes
- **Tailwind classes**: Add `{.class-name}` for custom styling

### Recently Added Media Carousel

Use the `recently_added_media` widget to show the posters of the newest items
on the media server:

```markdown
{{ widget:recently_added_media }}
{{ widget:recently_added_media libraries="Movies, TV Shows" limit=12 }}
```

The widget reads the newest items of each library. Then it sorts all the items
by the date they were added, newest first, and shows the first items. Thus one
library cannot fill the carousel.

- `libraries` (optional): the names of the libraries to show, with commas
  between them. Case does not matter. A name that is not on the server gives no
  items. If you do not set `libraries`, the widget uses the libraries that are
  enabled in Wizarr for the server. If Wizarr has no library list for the
  server, the widget uses all the libraries.
- `limit` (optional): the maximum number of posters. The default is 6.

The **Add... → Recently Added Media** menu item in the wizard-step editor
inserts this syntax for you.

### Plex Collection Carousel

For Plex wizard steps, use the `collection_media` widget to show posters from a
named collection:

```markdown
{{ widget:collection_media collection="Summer Blockbusters" limit=15 }}
```

The collection name is matched case-insensitively across the Plex server's
libraries. The optional `limit` parameter caps the number of posters and
defaults to 15. Set it to `0` to show the entire collection. The
**Add... → Collection Media** menu item in the wizard-step editor inserts this
syntax for you.

### Get the App

The **Get the app** block shows the guest which app to install:

```markdown
{{ widget:get_the_app }}
```

The browser of the guest finds the device. The block shows this device first,
under **On this device**, with a large **Get the app** button. All other devices
are below, in the groups **TV**, **Phone and tablet** and **Computer**. The link
**See all apps** opens the list of apps of the project.

- **On a computer**, the first button is **Open in your browser**. It opens the
  external URL of the server (Servers → edit the server). If the server has no
  external URL, the block does not show this button. It never shows the internal
  address.
- **When Wizarr does not know the device**, the guest sees the full list. The
  list also works without JavaScript.
- **The links are official.** They come from the download pages of Plex, Jellyfin
  and Emby. A device without an official app is not in the list.
- The block is for Plex, Jellyfin and Emby. For Audiobookshelf, it shows one
  button that opens the site of the project. For another server type, guests see
  nothing in its place.
- In a bundle, the block uses the server of the invitation. To choose the apps
  yourself, add `server`: `{{ widget:get_the_app server="jellyfin" }}`. The values
  are `plex`, `jellyfin` and `emby`.

The default download steps of Plex, Jellyfin and Emby use this block. After an
update, a download step that you did not change becomes the new default step: the
block replaces the **Watch Anywhere** card and the button. Wizarr does not change
a step that you saved in the editor, even when you changed no text. To use the
block in such a step, replace the old button line with the block.

The **Add... → Get the app** button in the step editor inserts this syntax for
you.

### Image

The **Image** block shows one picture with a caption:

```markdown
{{ widget:image url="https://example.com/menu.png" caption="Open the menu" }}
```

- `url`: the web address of the picture. It must start with `https://` or
  `http://`. Use `https://` when guests open Wizarr with `https://`, because a
  browser can block other pictures. You cannot upload a picture to Wizarr.
- `caption`: the text below the picture. It can have variables, for example
  `caption="The first page of {{ server_name }}"`.
- `alt` (optional): the text for guests who cannot see the picture. Without it,
  Wizarr uses the caption.

The browser of the guest loads the picture from its address. Thus the other site
sees the IP address of the guest. Use a site that you trust.

The **Add... → Image** button in the step editor inserts this syntax for you.

### Slideshow

The **Slideshow** block shows a list of pictures, one at a time:

```markdown
{{ widget:slideshow
  url="https://example.com/1.png" caption="Open the menu"
  url="https://example.com/2.png" caption="Tap Settings" alt="The menu with Settings at the end"
}}
```

Each `url` starts a new picture. The `caption` and the `alt` after it are for this
picture. The rules for each picture are the same as for the **Image** block.

- The guest moves with a swipe, with the buttons **Previous picture** and
  **Next picture**, or with the arrow keys, Home and End.
- The slideshow does not move by itself.
- The browser loads a picture only when the guest comes near it, so many pictures
  do not make the page slow.
- The buttons of the slideshow do not count for **Require User Interaction**. Add
  a link or a button to the step for that.

The **Add... → Slideshow** button in the step editor inserts this syntax for you.

### When a Block Is Wrong

If a block has a wrong address, no content or a typing error in its name, guests
see nothing in its place. The rest of the step stays correct. When you are signed
in as an admin, the preview shows a yellow note that says what to change. Only
admins see this note.

### Templates in Shared Bundles

You can import and export third-party bundles. Wizarr stores their content and applies the same rendering rules to imported and edited steps.

Wizarr renders step templates in a Jinja sandbox. A template cannot read Python internals or run commands on the server.

Templates can use `server_name`, `server_type`, `server_url`, `external_url`, and the application settings, for example `discord_id` or `overseerr_url`. `server_url` and `external_url` both give the public address of the server: the external URL when you set one, and the server URL when you did not. A step never shows the internal URL of a server that has an external URL. The same values are available through `settings`, for example `settings.server_name`. Wizarr does not give templates settings with credential names (passwords, tokens, secrets, and API keys), sessions, or Python objects.

Steps can also greet the guest by name. See [Variables of the invitation](#variables-of-the-invitation).

You can use the usual Jinja features: conditions, loops, `set`, `with`, macros, filters, and string methods. For translations, use `{{ _("Welcome") }}`, `{{ _("Welcome to %(name)s", name=server_name) }}`, or `{% trans %}...{% endtrans %}`. `url_for` is available for links to Wizarr pages and static files.

Cards, buttons, and media widgets remain available. For example:

```markdown
|||
## {{ _("Welcome") }}

{{ server_name }}

{{ widget:button url="external_url" text=_("Open") }}
|||
```

Templates cannot include, import, or extend other templates, and cannot use recursive loops. Wizarr also stops a template that runs too many loop iterations or function calls, or that makes very large text. Wizarr shows a step error when this occurs.

Wizarr shows the HTML in a step as you write it, including styles, scripts, and iframes. Titles display as plain text. Before you import a bundle from a third party, read its steps: their HTML and scripts run in the wizard for each invited user.

### Requiring User Interaction

You can force users to engage with step content before allowing them to proceed to the next step. This is useful for ensuring users actually download apps, read important information, or acknowledge terms.

#### How It Works

1. **Enable "Require Interaction"** when creating or editing a step in the admin interface
2. **Add interactive elements** like links or buttons to your step content
3. **Users must click** on at least one link or button before the "Next" button becomes enabled

A step without a link and without a button does not block the "Next" button.

#### Example Step Content

```markdown
# Download the Plex App

Before you can access our media library, you'll need to download the Plex app for your device.

**Choose your platform:**

[📱 Download for iOS](https://apps.apple.com/app/plex/id383457673){:target="_blank" .btn}
[🤖 Download for Android](https://play.google.com/store/apps/details?id=com.plexapp.android){:target="_blank" .btn}
[💻 Download for Windows](https://www.plex.tv/media-server-downloads/?cat=plex+desktop&plat=windows#plex-app){:target="_blank" .btn}

Click one of the download buttons above to continue.
```

#### Visual Feedback

- **Disabled Next Button**: Appears dimmed with reduced opacity until interaction occurs
- **Visual Indicators**: The button shows "not-allowed" cursor when hovered
- **Automatic Enable**: As soon as the user clicks any link or button, the Next button becomes active

***

## 5 · Legacy File-Based Steps (Fallback)

While the database-backed approach is recommended, Wizarr still supports file-based steps as a fallback.

### File Structure

```
wizard_steps/
├── plex/
│   ├── 01_download.md
│   ├── 02_setup.md
│   └── 99_tips.md
├── jellyfin/
│   ├── 01_download.md
│   └── 02_about.md
├── emby/
│   ├── 01_download.md
│   └── 02_about.md
├── audiobookshelf/
│   └── 01_intro.md
├── romm/
│   └── 01_intro.md
└── komga/
    ├── 01_intro.md
    ├── 02_access.md
    ├── 03_features.md
    └── 04_tips.md
```

### File-Based Front Matter

```yaml
---
title: Download the App
require: true
---

# Your content here
```

### When Files Are Used

- **No database steps exist** for the server type
- **Database is unavailable** (during migrations, etc.)
- **Fallback behavior** ensures the wizard always works

***

## 6 · Access Control

### Wizard Access Control

By default, wizard access is restricted to:
- **Authenticated users** (logged-in admins)
- **Users with valid invitation codes** (stored in session)

### Disabling Access Control

Set the `wizard_acl_enabled` setting to `false` to allow unrestricted access to the wizard.

### Visitors Without Access

When a visitor opens `/wizard/` or a wizard step without access, Wizarr shows a
help page at `/wizard/help`. It does not show the admin login.

- If **Protect Wizard Access** is on, the help page tells the visitor to open
  the link from their invitation. It does not show wizard steps.
- If **Protect Wizard Access** is off, the help page has a link to the wizard
  steps of each server type. Thus you can send `/wizard/` to users who want to
  read the steps again after they sign up.

***

## 7 · Previewing and Testing

### Preview Options

1. **Click "Preview"** button when editing steps
2. **Visit `/wizard`** while logged in to test the full flow
3. **Use invitation links** to test the user experience

### Testing Multi-Server Flows

1. **Create an invitation** for multiple servers
2. **Use the invitation link** to test the combined flow
3. **Verify step order** and content display

***

## 8 · Advanced Features

### Step Ordering

- **Database steps**: Automatically ordered by position
- **File-based steps**: Ordered alphabetically (use `01_`, `02_` prefixes)
- **Bundle steps**: Drag and drop to reorder

### Dynamic Content

Steps can reference server settings and configuration:

```markdown
Welcome to **{{ server_name }}**!

Your server is available at: {{ server_url }}
```

`{{ server_url }}` is the address for your users: the external URL of the server when one is set (Servers → edit the server), and the server URL when it is not. `{{ external_url }}` gives the same address.

Before and after the join, these are the name and the address of the server of the invitation.

When your users reach the server on more than one address, for example at home and on a VPN, add the others in **Other external URLs** (Servers → edit the server), one on each line:

```
wizarr.home.example.com = https://media.home.example.com
wizarr.vpn.example.com = https://media.vpn.example.com
```

A user who opens Wizarr on `wizarr.vpn.example.com` then gets `https://media.vpn.example.com` in the steps and on the last page. On all other addresses of Wizarr, the user gets the external URL. An address without a port is for all ports. When you set a [Public Address](../getting-started/reverse-proxy.md#public-address-for-links), all invitation links start with it, so a user who opens a link is on that address. Behind a reverse proxy, Wizarr must know the address that the user opened: see [Reverse Proxy](../getting-started/reverse-proxy.md).

These URLs are not secret: a person with an invitation can find them.

### Variables of the Invitation

These variables come from the invitation of the guest:

| Variable | Value |
|----------|-------|
| `{{ guest_name }}` | **Name of the guest** of the invitation |
| `{{ guest_message }}` | **Message for the guest** of the invitation. Its line breaks stay |
| `{{ invite_expires }}` | The date when the link stops, in the language of the page, for example "Dec 31, 2026" |
| `{{ access_days }}` | **Duration** of the invitation: the number of days that the guest keeps access |

You write the name and the message under **Advanced Options** when you create the invitation, or send them with the [API](../API.md). For example:

```markdown
# Hi {{ guest_name or "there" }}!

{{ guest_message }}

{% if invite_expires %}This link works until {{ invite_expires }}.{% endif %}
{% if access_days %}Your access is for {{ access_days }} days.{% endif %}
```

- **A variable without a value is empty.** Use `or` for another text, or `{% if %}` to hide the sentence.
- **Everybody who has the link can read these values**, in a step before the join also without an account. Do not write private information in them.
- **When many people use one link**, all of them see the same name and the same message.
- Wizarr shows the values as plain text. HTML, Markdown and template code in them have no effect. Do not use the `e` filter on them, and do not put them in a code block.
- In the admin preview and in a public guide there is usually no invitation. Then the variables are empty.
- The label of an invitation is not a variable: guests never see it.

***

## 9 · Best Practices

### Content Guidelines

- **Keep steps concise** - users want to get started quickly
- **Use clear calls-to-action** - make buttons and links obvious
- **Test on mobile** - many users will access on phones
- **Include screenshots** - visual aids help understanding
- **Use interaction requirements wisely** - only require interaction for critical steps like app downloads or terms acceptance

### Step Organization

- **Start with essentials** - app download, account setup
- **End with optional content** - advanced features, tips
- **Use logical progression** - each step builds on the previous
- **Consider user journey** - think about what they need when

### Bundle Strategy

- **Create specific bundles** for different user types
- **VIP users** might get extended onboarding
- **Family members** might need simpler instructions
- **Power users** might want advanced configuration steps

***

## 10 · Migration from File-Based Steps

If you're upgrading from an older version with file-based steps:

1. **Database steps take precedence** - they'll be used if they exist
2. **File-based steps remain** as fallback
3. **Import existing files** through the admin interface
4. **Gradually migrate** to database-backed approach
5. **Test thoroughly** before removing file-based steps

***

## 11 · Troubleshooting

### Common Issues

| Problem | Solution |
|---------|----------|
| Steps not showing | Check server type matches invitation |
| Wrong step order | Verify position values in database |
| Missing steps | Check the category of the step and the wizard bundle of the invitation. An invitation with a bundle shows only the steps of the bundle |
| Bundle not working | Verify bundle assignment on invitation |
| Next button won't enable | Click a link or a button in the step, or turn off "Require Interaction" for the step |

### Debug Tips

1. **Check admin logs** for wizard-related errors
2. **Verify database connectivity** for step loading
3. **Test with different server types** to isolate issues
4. **Use browser dev tools** to inspect step loading

***

## 12 · FAQ

| Question | Answer |
|----------|---------|
| Can I disable the wizard entirely? | Yes, don't create any steps and remove existing ones |
| Do I need to know HTML/CSS? | No, Markdown is sufficient for most use cases |
| Can I use custom JavaScript? | Not directly, but you can use interactive Markdown elements |
| How do I backup my wizard steps? | Export through the admin interface or backup your database |
| Can I preview changes before publishing? | Yes, use the preview button in the step editor |

***

That's it! 🎉

Wizarr's wizard system gives you complete control over your user onboarding experience. Whether you use simple default steps or create elaborate custom bundles, your users will have a smooth, guided introduction to your media server.

Start with the admin interface, create your first step, and watch your users get set up faster than ever before! ✨
