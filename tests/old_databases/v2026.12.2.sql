-- A database made by the code of tag v2026.12.2, with that code and its own
-- environment: `flask db upgrade`, a first start (it adds the default steps),
-- three made-up servers, and two changes in the step editor over HTTP:
--  * Jellyfin "Download": a new sentence ("Ask Sam ..."), the same button.
--  * "My button": a new step with the default text and another address.
-- The admin account and the settings of that session are not in this file.
-- tests/test_wizard_upgrade.py starts the current code on it.
PRAGMA foreign_keys=OFF;
BEGIN TRANSACTION;
CREATE TABLE alembic_version (
	version_num VARCHAR(32) NOT NULL, 
	CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num)
);
INSERT INTO alembic_version VALUES('20261221_admin_whats_new_seen');
CREATE TABLE notification (
	id INTEGER NOT NULL, 
	name VARCHAR NOT NULL, 
	type VARCHAR NOT NULL, 
	url VARCHAR NOT NULL, 
	username VARCHAR, 
	password VARCHAR, channel_id INTEGER, notification_events VARCHAR DEFAULT 'user_joined,update_available' NOT NULL, telegram_bot_token VARCHAR, telegram_chat_id VARCHAR, pushover_user_key VARCHAR, pushover_api_token VARCHAR, 
	PRIMARY KEY (id)
);
CREATE TABLE settings (
	id INTEGER NOT NULL, 
	"key" VARCHAR NOT NULL, 
	value VARCHAR, 
	PRIMARY KEY (id), 
	UNIQUE ("key")
);
CREATE TABLE IF NOT EXISTS "identity" (
	id INTEGER NOT NULL, 
	primary_email VARCHAR, 
	primary_username VARCHAR, 
	created_at DATETIME NOT NULL, nickname VARCHAR, 
	PRIMARY KEY (id)
);
CREATE TABLE IF NOT EXISTS "library" (
	id INTEGER NOT NULL, 
	external_id VARCHAR NOT NULL, 
	name VARCHAR NOT NULL, 
	enabled BOOLEAN NOT NULL, 
	server_id INTEGER, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_library_external_server UNIQUE (external_id, server_id), 
	FOREIGN KEY(server_id) REFERENCES media_server (id)
);
CREATE TABLE wizard_bundle (
	id INTEGER NOT NULL, 
	name VARCHAR NOT NULL, 
	description VARCHAR, 
	PRIMARY KEY (id)
);
CREATE TABLE IF NOT EXISTS "wizard_bundle_step" (
	id INTEGER NOT NULL, 
	bundle_id INTEGER NOT NULL, 
	step_id INTEGER NOT NULL, 
	position INTEGER NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_bundle_pos UNIQUE (bundle_id, position), 
	FOREIGN KEY(bundle_id) REFERENCES wizard_bundle (id) ON DELETE CASCADE, 
	FOREIGN KEY(step_id) REFERENCES wizard_step (id) ON DELETE CASCADE
);
CREATE TABLE webauthn_credential (
	id INTEGER NOT NULL, 
	admin_account_id INTEGER NOT NULL, 
	credential_id BLOB NOT NULL, 
	public_key BLOB NOT NULL, 
	sign_count INTEGER NOT NULL, 
	name VARCHAR NOT NULL, 
	created_at DATETIME NOT NULL, 
	last_used_at DATETIME, 
	PRIMARY KEY (id), 
	FOREIGN KEY(admin_account_id) REFERENCES admin_account (id), 
	UNIQUE (credential_id)
);
CREATE TABLE IF NOT EXISTS "media_server" (
	id INTEGER NOT NULL, 
	name VARCHAR NOT NULL, 
	server_type VARCHAR NOT NULL, 
	url VARCHAR NOT NULL, 
	api_key VARCHAR, 
	verified BOOLEAN NOT NULL, 
	created_at DATETIME NOT NULL, 
	external_url VARCHAR, 
	allow_downloads BOOLEAN DEFAULT 0 NOT NULL, 
	allow_live_tv BOOLEAN DEFAULT 0 NOT NULL, allow_mobile_uploads BOOLEAN DEFAULT '0' NOT NULL, hide_users_from_login BOOLEAN DEFAULT 1 NOT NULL, 
	PRIMARY KEY (id)
);
INSERT INTO media_server VALUES(1,'Family Plex','plex','http://plex.lan','made-up',0,'2026-12-29 14:44:50.176521',NULL,0,0,0,1);
INSERT INTO media_server VALUES(2,'Family Jellyfin','jellyfin','http://jellyfin.lan','made-up',0,'2026-12-29 14:44:50.176524',NULL,0,0,0,1);
INSERT INTO media_server VALUES(3,'Family Emby','emby','http://emby.lan','made-up',0,'2026-12-29 14:44:50.176524',NULL,0,0,0,1);
CREATE TABLE ombi_connection (
	id INTEGER NOT NULL, 
	connection_type VARCHAR DEFAULT 'ombi' NOT NULL, 
	name VARCHAR NOT NULL, 
	url VARCHAR, 
	api_key VARCHAR, 
	media_server_id INTEGER NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, provision_plex_users BOOLEAN DEFAULT '0' NOT NULL, enable_watchlist_sync BOOLEAN DEFAULT '0' NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(media_server_id) REFERENCES media_server (id) ON DELETE CASCADE
);
CREATE TABLE expired_user (
	id INTEGER NOT NULL, 
	original_user_id INTEGER NOT NULL, 
	username VARCHAR NOT NULL, 
	email VARCHAR, 
	invitation_code VARCHAR, 
	server_id INTEGER, 
	expired_at DATETIME NOT NULL, 
	deleted_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(server_id) REFERENCES media_server (id)
);
CREATE TABLE IF NOT EXISTS "invite_library" (
	invite_id INTEGER NOT NULL, 
	library_id INTEGER NOT NULL, 
	PRIMARY KEY (invite_id, library_id), 
	FOREIGN KEY(invite_id) REFERENCES invitation (id) ON DELETE CASCADE, 
	FOREIGN KEY(library_id) REFERENCES library (id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS "invitation_server" (
	invite_id INTEGER NOT NULL, 
	server_id INTEGER NOT NULL, 
	used BOOLEAN NOT NULL, 
	used_at DATETIME, 
	expires DATETIME, 
	PRIMARY KEY (invite_id, server_id), 
	FOREIGN KEY(invite_id) REFERENCES invitation (id) ON DELETE CASCADE, 
	FOREIGN KEY(server_id) REFERENCES media_server (id) ON DELETE CASCADE
);
CREATE TABLE api_key (
	id INTEGER NOT NULL, 
	name VARCHAR NOT NULL, 
	key_hash VARCHAR NOT NULL, 
	created_at DATETIME NOT NULL, 
	last_used_at DATETIME, 
	created_by_id INTEGER NOT NULL, 
	is_active BOOLEAN NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(created_by_id) REFERENCES admin_account (id), 
	UNIQUE (key_hash)
);
CREATE TABLE IF NOT EXISTS "wizard_step" (
	id INTEGER NOT NULL, 
	server_type VARCHAR NOT NULL, 
	category VARCHAR DEFAULT 'post_invite' NOT NULL, 
	position INTEGER NOT NULL, 
	title VARCHAR, 
	markdown TEXT NOT NULL, 
	requires JSON, 
	require_interaction BOOLEAN, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_step_server_category_pos UNIQUE (server_type, category, position)
);
INSERT INTO wizard_step VALUES(1,'audiobookshelf','post_invite',0,'{{ _(''What is Audiobookshelf?'') }}',unistr('## 🎧 {{ _(''Welcome to Our Audiobookshelf Server'') }}\u000a\u000a{{ _(''Great news — you now have access to our **audiobook & podcast library** through Audiobookshelf!'') }}\u000a{{ widget:recently_added_media }}\u000a\u000a|||\u000a### 📚 {{ _(''What is Audiobookshelf?'') }}\u000a\u000a{{ _(''Audiobookshelf is a self-hosted audiobook and podcast server that lets people share their audio collections with friends and family. If you\\''re here, it means you\\''ve been invited to join ours — welcome!'') }}\u000a|||\u000a\u000a|||\u000a### 🎧 {{ _(''What You\\''ll Get'') }}\u000a- {{ _(''Access to our constantly updated audiobooks and podcasts'') }}\u000a- {{ _(''Listen on-demand or download for offline listening'') }}\u000a- {{ _(''Track your progress across all devices'') }}\u000a|||'),'[]',0,'2026-12-29 14:44:49.861698','2026-12-29 14:44:49.861702');
INSERT INTO wizard_step VALUES(2,'audiobookshelf','post_invite',1,'{{ _(''Download Audiobookshelf Clients'') }}',unistr('## 💾 {{ _(''Download Audiobookshelf Clients'') }}\u000a\u000a{{ _(''Audiobookshelf has many clients from which you can listen to our audiobooks!'') }}\u000a\u000a|||\u000a### 📺 {{ _(''Listen Anywhere'') }}\u000a{{ _(''Audiobookshelf works almost everywhere — install the app on your favourite devices:'') }}\u000a\u000a- 📱 **ShelfPlayer (iOS)**  \u000a- 📱 **Plappa (iOS)**  \u000a- 📱 **Lissen (Android)**  \u000a- 📱 **Buchable (Android)**  \u000a- 📱 **Audiobookshelf (Android/iOS BETA)**  \u000a- 🌐 **{{ _(''Web App'') }}**\u000a\u000a|||'),'[]',0,'2026-12-29 14:44:49.861703','2026-12-29 14:44:49.861704');
INSERT INTO wizard_step VALUES(3,'audiobookshelf','post_invite',2,'{{ _(''Tips for the best experience'') }}',unistr('## 🎧 {{ _(''Get the best listening experience'') }}\u000a\u000a{{ _(''Audiobookshelf offers great features, but here\\''s how to make sure you get the best experience:'') }}\u000a\u000a1. **{{ _(''Download for offline listening'') }}** – {{ _(''Tap any audiobook → Download to enjoy without internet'') }}\u000a2. **{{ _(''Adjust playback speed'') }}** – {{ _(''Player controls → set speed from 0.5x to 3x'') }}\u000a3. **{{ _(''Enable sleep timer'') }}** – {{ _(''Perfect for bedtime listening — auto-stops playback'') }}\u000a\u000a*{{ _(''Happy listening!'') }}* 🎧\u000a\u000a\u000a\u000a{{ widget:button url="external_url" text=_("Go to Audiobookshelf") }}'),'[]',0,'2026-12-29 14:44:49.861704','2026-12-29 14:44:49.861705');
INSERT INTO wizard_step VALUES(4,'komga','post_invite',0,'{{ _(''What is Komga?'') }}',unistr('## 📚 {{ _(''Welcome to Our Komga Server'') }}\u000a\u000a{{ _(''Great news — you now have access to our **digital comic and manga library** through Komga!'') }}\u000a{{ widget:recently_added_media }}\u000a\u000a|||\u000a### 📖 {{ _(''What is Komga?'') }}\u000a\u000a{{ _(''Komga is a free, open-source media server designed specifically for comics, manga, and digital books. If you\\''re here, it means you\\''ve been invited to join our library — welcome!'') }}\u000a|||\u000a\u000a|||\u000a### 🎯 {{ _(''What You\\''ll Get'') }}\u000a- {{ _(''Access to our constantly updated collection of comics and manga'') }}\u000a- {{ _(''Read online directly in your browser'') }}\u000a- {{ _(''Download for offline reading on your favorite devices'') }}\u000a- {{ _(''Track your reading progress automatically'') }}\u000a- {{ _(''Support for multiple formats (CBZ, CBR, PDF, EPUB)'') }}\u000a|||'),'[]',0,'2026-12-29 14:44:49.861705','2026-12-29 14:44:49.861706');
INSERT INTO wizard_step VALUES(5,'komga','post_invite',1,'{{ _(''Download Komga Clients'') }}',unistr('## 💾 {{ _(''Download Komga Clients'') }}\u000a\u000a{{ _(''Komga has many compatible readers from which you can enjoy your comics and manga!'') }}\u000a\u000a|||\u000a### 📱 {{ _(''Read Anywhere'') }}\u000a\u000a{{ _(''Komga works with many popular comic readers — install apps on your favorite devices:'') }}\u000a\u000a- 📱 **{{ _(''Mobile'') }}**: {{ _(''iOS (Panels, Chunky) & Android (Mihon/Tachiyomi, Komga Client)'') }}\u000a- 🖥️ **{{ _(''Desktop'') }}**: {{ _(''Windows (CDisplayEx, YACReader), macOS & Linux (YACReader)'') }}\u000a- 📺 **{{ _(''Tablets'') }}**: {{ _(''iPad & Android tablets with comic reader apps'') }}\u000a- 🌐 **{{ _(''Web App'') }}**: {{ _(''Read instantly in your browser at'') }} {{ server_url }}\u000a- 📖 **{{ _(''E-Readers'') }}**: {{ _(''KOReader and other OPDS-compatible readers'') }}\u000a|||\u000a\u000a{{ widget:button url="https://komga.org/guides/apps.html" text=_("📚 View Compatible Readers") }}'),'[]',0,'2026-12-29 14:44:49.861706','2026-12-29 14:44:49.861706');
INSERT INTO wizard_step VALUES(6,'komga','post_invite',2,'{{ _(''Library Features'') }}',unistr('## ✨ {{ _(''Komga Features'') }}\u000a\u000a{{ _(''Discover all the features available to enhance your reading experience!'') }}\u000a\u000a|||\u000a### 📖 {{ _(''Reading Experience'') }}\u000a\u000a- **{{ _(''Webtoon Mode'') }}**: {{ _(''Perfect for manga and webtoons with continuous scrolling'') }}\u000a- **{{ _(''Page-by-Page'') }}**: {{ _(''Traditional comic book reading experience'') }}\u000a- **{{ _(''Zoom & Pan'') }}**: {{ _(''Get detailed views of artwork'') }}\u000a- **{{ _(''Auto Bookmarks'') }}**: {{ _(''Your progress is saved automatically'') }}\u000a|||\u000a\u000a|||\u000a### 🗂️ {{ _(''Organization'') }}\u000a\u000a- **{{ _(''Series Collections'') }}**: {{ _(''Browse comics organized by series'') }}\u000a- **{{ _(''Custom Collections'') }}**: {{ _(''Curated collections by themes and genres'') }}\u000a- **{{ _(''Smart Tags'') }}**: {{ _(''Filter by genres, authors, publishers, and more'') }}\u000a- **{{ _(''Advanced Search'') }}**: {{ _(''Find specific titles instantly'') }}\u000a|||\u000a\u000a|||\u000a### 👤 {{ _(''Personal Features'') }}\u000a\u000a- **{{ _(''Reading Progress'') }}**: {{ _(''Track which issues you\\''ve completed'') }}\u000a- **{{ _(''Continue Reading'') }}**: {{ _(''Pick up exactly where you left off'') }}\u000a- **{{ _(''Reading Lists'') }}**: {{ _(''Create and manage custom reading lists'') }}\u000a- **{{ _(''On Deck'') }}**: {{ _(''See your next suggested reads'') }}\u000a|||'),'[]',0,'2026-12-29 14:44:49.861707','2026-12-29 14:44:49.861707');
INSERT INTO wizard_step VALUES(7,'komga','post_invite',3,'{{ _(''Tips for the best experience'') }}',unistr('## 📚 {{ _(''Get the best reading experience'') }}\u000a\u000a{{ _(''Komga offers a great reading experience, but here\\''s how to make it even better:'') }}\u000a\u000a1. **{{ _(''Choose the right reader mode'') }}** – {{ _(''Use webtoon mode for manga, page-by-page for traditional comics'') }}\u000a2. **{{ _(''Adjust reading direction'') }}** – {{ _(''Settings → Reader → set right-to-left for manga'') }}\u000a3. **{{ _(''Enable dark mode'') }}** – {{ _(''Easier on your eyes during night reading sessions'') }}\u000a4. **{{ _(''Use full-screen mode'') }}** – {{ _(''Press F11 in browser for distraction-free reading'') }}\u000a5. **{{ _(''Download for offline'') }}** – {{ _(''Download comics to mobile apps for reading without internet'') }}\u000a\u000a*{{ _(''Happy reading!'') }}* 📖\u000a\u000a{{ widget:button url="external_url" text=_("Go to Komga") }}'),'[]',0,'2026-12-29 14:44:49.861707','2026-12-29 14:44:49.861708');
INSERT INTO wizard_step VALUES(8,'plex','post_invite',0,'{{ _(''What is Plex?'') }}',unistr('## 🎬 {{ _(''Welcome to Our Plex Server'') }}\u000a\u000a{{ _(''Great news — you now have access to our **media library** through Plex!'') }}\u000a{{ widget:recently_added_media }}\u000a\u000a|||\u000a### 📺 {{ _(''What is Plex?'') }}\u000a\u000a{{ _(''Plex lets people share their film and TV libraries with friends and family. If you\\''re here, it means you\\''ve been invited to join ours — welcome!'') }}\u000a|||\u000a\u000a|||\u000a### 🎬 {{ _(''What You\\''ll Get'') }}\u000a- {{ _(''Access to our constantly updated list of movies and shows'') }}\u000a- {{ _(''Watch on-demand or download for offline viewing'') }}\u000a- {{ _(''Personalised watchlists & recommendations'') }}\u000a|||'),'[]',0,'2026-12-29 14:44:49.861708','2026-12-29 14:44:49.861708');
INSERT INTO wizard_step VALUES(9,'plex','post_invite',1,'{{ _(''Download Plex Clients'') }}',unistr('## 💾 {{ _(''Download Plex Clients'') }}\u000a\u000a{{ _(''Plex has many clients from which you can view our media!'') }}\u000a\u000a|||\u000a### 📺 {{ _(''Watch Anywhere'') }}\u000a\u000a{{ _(''Plex works almost everywhere — install the app on your favourite devices:'') }}\u000a\u000a- 📱 **{{ _(''Mobile'') }}**: {{ _(''iOS & Android phones/tablets'') }}\u000a- 🖥️ **{{ _(''Desktop'') }}**: {{ _(''Windows, macOS, Linux'') }}\u000a- 📺 **{{ _(''Smart TVs & Streaming Devices'') }}**: {{ _(''Apple TV, Fire TV, Roku, Chromecast'') }}\u000a- 🎮 **{{ _(''Consoles'') }}**: {{ _(''PlayStation & Xbox'') }}\u000a- 🌐 **{{ _(''Web App'') }}**: {{ _(''Watch instantly in your browser'') }}\u000a|||\u000a\u000a{{ widget:button url="https://www.plex.tv/media-server-downloads/#plex-app" text=_("⬇️ Download Plex Clients") }}'),'[]',0,'2026-12-29 14:44:49.861709','2026-12-29 14:44:49.861711');
INSERT INTO wizard_step VALUES(10,'plex','post_invite',2,'{{ _(''Tips for the best experience'') }}',unistr('## 🎞 {{ _(''Get the best quality'') }}\u000a\u000a{{ _(''Plex sometimes defaults to low quality or shows its own adverts first. Here\\''s how to fix that:'') }}\u000a\u000a1. **{{ _(''Disable trailers & extras'') }}** – {{ _(''Settings → Experience → untick'') }} *{{ _(''Show cinematic trailers'') }}*  \u000a2. **{{ _(''Force original quality'') }}** – {{ _(''Settings → Playback → set'') }} *{{ _(''Automatic'') }}* {{ _(''to'') }} *{{ _(''Original'') }}*  \u000a3. **{{ _(''Use a wired connection'') }}** {{ _(''if you\\''re on a smart-TV for stutter-free 4K.'') }}\u000a\u000a*{{ _(''Happy viewing!'') }}* 🍿\u000a\u000a\u000a\u000a{{ widget:button url="https://app.plex.tv/desktop/#!/" text=_("Go to Plex") }}'),'[]',0,'2026-12-29 14:44:49.861711','2026-12-29 14:44:49.861711');
INSERT INTO wizard_step VALUES(11,'emby','post_invite',0,'{{ _(''What is Emby?'') }}',unistr('## 🎬 {{ _(''Welcome to Our Emby Server'') }}\u000a\u000a{{ _(''Great news — you now have access to our **media library** through Emby!'') }}\u000a{{ widget:recently_added_media }}\u000a\u000a|||\u000a### 📺 {{ _(''What is Emby?'') }}\u000a\u000a{{ _(''Emby is a powerful media server that lets people share their film and TV libraries with friends and family. If you\\''re here, it means you\\''ve been invited to join ours — welcome!'') }}\u000a|||\u000a\u000a|||\u000a### 🎬 {{ _(''What You\\''ll Get'') }}\u000a- {{ _(''Access to our constantly updated list of movies and shows'') }}\u000a- {{ _(''Watch on-demand or download for offline viewing'') }}\u000a- {{ _(''Personalised watchlists & recommendations'') }}\u000a|||'),'[]',0,'2026-12-29 14:44:49.861712','2026-12-29 14:44:49.861712');
INSERT INTO wizard_step VALUES(12,'emby','post_invite',1,'{{ _(''Download Emby Clients'') }}',unistr('## 💾 {{ _(''Download Emby Clients'') }}\u000a\u000a{{ _(''Emby has many clients from which you can view our media!'') }}\u000a\u000a|||\u000a### 📺 {{ _(''Watch Anywhere'') }}\u000a\u000a{{ _(''Emby works almost everywhere — install the app on your favourite devices:'') }}\u000a\u000a- 📱 **{{ _(''Mobile'') }}**: {{ _(''iOS & Android phones/tablets'') }}\u000a- 🖥️ **{{ _(''Desktop'') }}**: {{ _(''Windows, macOS, Linux'') }}\u000a- 📺 **{{ _(''Smart TVs & Streaming Devices'') }}**: {{ _(''Apple TV, Fire TV, Roku, Chromecast, Android TV'') }}\u000a- 🎮 **{{ _(''Consoles'') }}**: {{ _(''PlayStation & Xbox'') }}\u000a- 🌐 **{{ _(''Web App'') }}**: {{ _(''Watch instantly in your browser'') }}\u000a|||\u000a\u000a{{ widget:button url="https://emby.media/download.html" text=_("⬇️ Download Emby Clients") }}'),'[]',0,'2026-12-29 14:44:49.861713','2026-12-29 14:44:49.861713');
INSERT INTO wizard_step VALUES(13,'emby','post_invite',2,'{{ _(''Tips for the best experience'') }}',unistr('## 🎞 {{ _(''Get the best quality'') }}\u000a\u000a{{ _(''Emby offers great quality, but here\\''s how to make sure you get the best experience:'') }}\u000a\u000a1. **{{ _(''Force original quality'') }}** – {{ _(''Settings → Playback → set'') }} *{{ _(''Automatic'') }}* {{ _(''to'') }} *{{ _(''Maximum'') }}*\u000a2. **{{ _(''Enable hardware decoding'') }}** – {{ _(''Settings → Playback → enable for smoother 4K'') }}\u000a3. **{{ _(''Use a wired connection'') }}** {{ _(''if you\\''re on a smart-TV for stutter-free 4K.'') }}\u000a\u000a*{{ _(''Happy viewing!'') }}* 🍿\u000a\u000a\u000a\u000a{{ widget:button url="external_url" text=_("Go to Emby") }}'),'[]',0,'2026-12-29 14:44:49.861713','2026-12-29 14:44:49.861714');
INSERT INTO wizard_step VALUES(14,'romm','post_invite',0,'Join RomM',unistr('## {{ _("Welcome to RomM") }}\u000a\u000a{{ _("Great news! You now have access to our game collection.") }}\u000a\u000a[{{ _("Open RomM") }}]({{ external_url or "" }}){target=_blank .btn}'),'[]',0,'2026-12-29 14:44:49.861714','2026-12-29 14:44:49.861714');
INSERT INTO wizard_step VALUES(15,'jellyfin','post_invite',0,'{{ _(''What is Jellyfin?'') }}',unistr('## 🎬 {{ _(''Welcome to Our Jellyfin Server'') }}\u000a\u000a{{ _(''Great news — you now have access to our **media library** through Jellyfin!'') }}\u000a{{ widget:recently_added_media }}\u000a\u000a|||\u000a### 📺 {{ _(''What is Jellyfin?'') }}\u000a\u000a{{ _(''Jellyfin is a free, open-source media server that lets people share their film and TV libraries with friends and family. If you\\''re here, it means you\\''ve been invited to join ours — welcome!'') }}\u000a|||\u000a\u000a|||\u000a### 🎬 {{ _(''What You\\''ll Get'') }}\u000a- {{ _(''Access to our constantly updated list of movies and shows'') }}\u000a- {{ _(''Watch on-demand or download for offline viewing'') }}\u000a- {{ _(''Personalised watchlists & recommendations'') }}\u000a|||'),'[]',0,'2026-12-29 14:44:49.861715','2026-12-29 14:44:49.861715');
INSERT INTO wizard_step VALUES(16,'jellyfin','post_invite',1,'{{ _(''Download Jellyfin Clients'') }}',unistr('## 💾 Download Jellyfin Clients\u000a\u000aJellyfin has many clients from which you can view our media!\u000a\u000aAsk Sam if you need help.\u000a\u000a|||\u000a### 📺 Watch Anywhere\u000a\u000aJellyfin works almost everywhere — install the app on your favourite devices:\u000a\u000a- 📱 **Mobile**: iOS & Android phones/tablets\u000a- 🖥️ **Desktop**: Windows, macOS, Linux\u000a- 📺 **Smart TVs & Streaming Devices**: Apple TV, Fire TV, Roku, Chromecast, Android TV\u000a- 🎮 **Consoles**: PlayStation & Xbox\u000a- 🌐 **Web App**: Watch instantly in your browser\u000a|||\u000a\u000a{{ widget:button url="https://jellyfin.org/downloads" text=_("⬇️ Download Jellyfin Clients") }}'),'[]',0,'2026-12-29 14:44:49.861715','2026-12-29 14:44:50.518746');
INSERT INTO wizard_step VALUES(17,'jellyfin','post_invite',2,'{{ _(''Tips for the best experience'') }}',unistr('## 🎞 {{ _(''Get the best quality'') }}\u000a\u000a{{ _(''Jellyfin offers great quality, but here\\''s how to make sure you get the best experience:'') }}\u000a\u000a1. **{{ _(''Force original quality'') }}** – {{ _(''Settings → Playback → set'') }} *{{ _(''Automatic'') }}* {{ _(''to'') }} *{{ _(''Maximum'') }}*\u000a2. **{{ _(''Enable hardware decoding'') }}** – {{ _(''Settings → Playback → enable for smoother 4K'') }}\u000a3. **{{ _(''Use a wired connection'') }}** {{ _(''if you\\''re on a smart-TV for stutter-free 4K.'') }}\u000a\u000a*{{ _(''Happy viewing!'') }}* 🍿\u000a\u000a\u000a\u000a{{ widget:button url="external_url" text=_("Go to Jellyfin") }}'),'[]',0,'2026-12-29 14:44:49.861716','2026-12-29 14:44:49.861716');
INSERT INTO wizard_step VALUES(18,'kavita','post_invite',0,'Welcome to Kavita!',unistr('## 📚 {{ _("Welcome to your digital library") }}\u000a\u000a{{ _("Great news! You now have access to our comic and manga collection.") }}\u000a\u000a{{ _("Kavita lets people share their digital libraries with friends. "\u000a      "Read comics, manga, and books directly in your browser or mobile app.") }}\u000a\u000a## 📖 {{ _("How do I read stuff?") }}\u000a\u000a{{ _("Open Kavita in your browser, sign in with your new account, "\u000a      "and start reading. You can also use mobile apps for a better experience.") }}\u000a\u000a[{{ _("Open Kavita") }}]({{ external_url }}){:target="_blank" .btn}'),'[]',0,'2026-12-29 14:44:49.861717','2026-12-29 14:44:49.861717');
INSERT INTO wizard_step VALUES(19,'kavita','post_invite',1,'Mobile Apps',unistr('## 📱 {{ _("Want to read on your phone?") }}\u000a\u000a{{ _("Download a comic reader app for the best mobile experience.") }}\u000a\u000a### {{ _("Android") }}\u000a- **Mihon (Tachiyomi)** – {{ _("Popular manga reader with Kavita support") }}\u000a- **Moon+ Reader** – {{ _("Great for comics and books") }}\u000a\u000a### {{ _("iOS") }}\u000a- **Panels** – {{ _("Premium comic reader with Kavita integration") }}\u000a- **Chunky Comic Reader** – {{ _("Full-featured comic reader") }}\u000a\u000a## 🔗 {{ _("Connect your app") }}\u000a\u000a{{ _("Use this OPDS URL in your reader app:") }}\u000a\u000a`{{ external_url }}/api/opds`\u000a\u000a{{ _("Login with your Kavita username and password.") }}'),'[]',0,'2026-12-29 14:44:49.861717','2026-12-29 14:44:49.861718');
INSERT INTO wizard_step VALUES(20,'kavita','post_invite',2,'What can I read?',unistr('## 📚 {{ _("Your library includes") }}\u000a\u000a{{ _("Browse collections of comics, manga, light novels, and digital books. "\u000a      "Everything is organized by series and automatically tracks your reading progress.") }}\u000a\u000a## 🎯 {{ _("Cool features") }}\u000a\u000a- **Reading Progress** – {{ _("Pick up exactly where you left off") }}\u000a- **Reading Lists** – {{ _("Create custom reading lists") }}\u000a- **Search & Filter** – {{ _("Find content by title, author, or genre") }}\u000a- **Dark Mode** – {{ _("Easy on the eyes for night reading") }}'),'[]',0,'2026-12-29 14:44:49.861718','2026-12-29 14:44:49.861718');
INSERT INTO wizard_step VALUES(21,'kavita','post_invite',3,'Tips for the best experience',unistr('## 📖 {{ _("Get the best reading experience") }}\u000a\u000a{{ _("Kavita has some handy settings to make reading more comfortable:") }}\u000a\u000a1. **{{ _("Set reading direction") }}** – {{ _("Settings → Reader → set manga to right-to-left") }}\u000a2. **{{ _("Enable dark mode") }}** – {{ _("Perfect for night reading") }}\u000a3. **{{ _("Use keyboard shortcuts") }}** – {{ _("Space for next page, arrows to navigate") }}\u000a\u000a*Happy reading!* 📚'),'[]',0,'2026-12-29 14:44:49.861719','2026-12-29 14:44:49.861719');
INSERT INTO wizard_step VALUES(22,'jellyfin','post_invite',3,'My button',unistr('## 💾 Download Jellyfin Clients\u000a\u000aJellyfin has many clients from which you can view our media!\u000a\u000a|||\u000a### 📺 Watch Anywhere\u000a\u000aJellyfin works almost everywhere — install the app on your favourite devices:\u000a\u000a- 📱 **Mobile**: iOS & Android phones/tablets\u000a- 🖥️ **Desktop**: Windows, macOS, Linux\u000a- 📺 **Smart TVs & Streaming Devices**: Apple TV, Fire TV, Roku, Chromecast, Android TV\u000a- 🎮 **Consoles**: PlayStation & Xbox\u000a- 🌐 **Web App**: Watch instantly in your browser\u000a|||\u000a\u000a{{ widget:button url="https://example.com/my-apps" text=_("⬇️ Download Jellyfin Clients") }}'),NULL,0,'2026-12-29 14:44:50.533096','2026-12-29 14:44:50.533098');
CREATE TABLE audit_log (
	id INTEGER NOT NULL, 
	event_type VARCHAR NOT NULL, 
	resource_type VARCHAR NOT NULL, 
	resource_id VARCHAR, 
	admin_id INTEGER, 
	admin_username VARCHAR NOT NULL, 
	ip_address VARCHAR, 
	user_agent VARCHAR, 
	endpoint VARCHAR, 
	method VARCHAR, 
	description TEXT NOT NULL, 
	details_json TEXT, 
	success BOOLEAN NOT NULL, 
	error_message TEXT, 
	timestamp DATETIME NOT NULL, 
	duration_ms INTEGER, 
	PRIMARY KEY (id), 
	FOREIGN KEY(admin_id) REFERENCES admin_account (id)
);
CREATE TABLE activity_snapshot (
	id INTEGER NOT NULL, 
	session_id INTEGER NOT NULL, 
	timestamp DATETIME NOT NULL, 
	position_ms BIGINT, 
	state VARCHAR NOT NULL, 
	transcoding_details TEXT, 
	bandwidth_kbps INTEGER, 
	quality VARCHAR, 
	subtitle_stream VARCHAR, 
	audio_stream VARCHAR, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(session_id) REFERENCES activity_session (id) ON DELETE CASCADE
);
CREATE TABLE historical_import_job (
	id INTEGER NOT NULL, 
	server_id INTEGER NOT NULL, 
	days_back INTEGER NOT NULL, 
	max_results INTEGER, 
	status VARCHAR(32) DEFAULT 'queued' NOT NULL, 
	total_fetched INTEGER DEFAULT '0' NOT NULL, 
	total_processed INTEGER DEFAULT '0' NOT NULL, 
	total_stored INTEGER DEFAULT '0' NOT NULL, 
	error_message TEXT, 
	created_at DATETIME NOT NULL, 
	started_at DATETIME, 
	finished_at DATETIME, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(server_id) REFERENCES media_server (id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS "invitation" (
                id INTEGER NOT NULL PRIMARY KEY,
                code VARCHAR NOT NULL,
                used BOOLEAN NOT NULL,
                used_at DATETIME,
                created DATETIME NOT NULL,
                used_by_id INTEGER,
                expires DATETIME,
                unlimited BOOLEAN,
                duration VARCHAR,
                specific_libraries VARCHAR,
                plex_allow_sync BOOLEAN,
                plex_home BOOLEAN,
                plex_allow_channels BOOLEAN,
                server_id INTEGER,
                wizard_bundle_id INTEGER,
                allow_downloads BOOLEAN,
                allow_live_tv BOOLEAN,
                allow_mobile_uploads BOOLEAN, max_active_sessions INTEGER, create_ldap_user BOOLEAN DEFAULT '0' NOT NULL, plex_filter_movies JSON, plex_filter_television JSON, plex_filter_music JSON,
                FOREIGN KEY(used_by_id) REFERENCES user (id) ON DELETE SET NULL,
                FOREIGN KEY(server_id) REFERENCES media_server (id) ON DELETE SET NULL,
                FOREIGN KEY(wizard_bundle_id) REFERENCES wizard_bundle (id) ON DELETE SET NULL
            );
CREATE TABLE IF NOT EXISTS "activity_session" (
                id INTEGER NOT NULL PRIMARY KEY,
                server_id INTEGER NOT NULL,
                session_id VARCHAR NOT NULL,
                user_name VARCHAR NOT NULL,
                user_id VARCHAR,
                media_title VARCHAR NOT NULL,
                media_type VARCHAR,
                media_id VARCHAR,
                series_name VARCHAR,
                season_number INTEGER,
                episode_number INTEGER,
                started_at DATETIME NOT NULL,
                active BOOLEAN DEFAULT 1 NOT NULL,
                duration_ms BIGINT,
                final_position_ms BIGINT,
                progress_percent FLOAT,
                device_name VARCHAR,
                client_name VARCHAR,
                ip_address VARCHAR,
                platform VARCHAR,
                player_version VARCHAR,
                transcoding_info TEXT,
                session_metadata TEXT,
                artwork_url VARCHAR,
                thumbnail_url VARCHAR,
                reference_id INTEGER,
                wizarr_user_id INTEGER,
                wizarr_identity_id INTEGER,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL,
                FOREIGN KEY(server_id) REFERENCES media_server (id) ON DELETE CASCADE,
                FOREIGN KEY(wizarr_user_id) REFERENCES user (id) ON DELETE CASCADE,
                FOREIGN KEY(wizarr_identity_id) REFERENCES identity (id) ON DELETE SET NULL
            );
CREATE TABLE IF NOT EXISTS "invitation_user" (
                invite_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                used_at DATETIME NOT NULL,
                server_id INTEGER,
                PRIMARY KEY (invite_id, user_id),
                FOREIGN KEY(invite_id) REFERENCES invitation (id) ON DELETE CASCADE,
                FOREIGN KEY(user_id) REFERENCES user (id) ON DELETE CASCADE,
                FOREIGN KEY(server_id) REFERENCES media_server (id) ON DELETE SET NULL
            );
CREATE TABLE IF NOT EXISTS "password_reset_token" (
	id INTEGER NOT NULL, 
	code VARCHAR NOT NULL, 
	user_id INTEGER NOT NULL, 
	created_at DATETIME NOT NULL, 
	expires_at DATETIME NOT NULL, 
	used BOOLEAN NOT NULL, 
	used_at DATETIME, 
	PRIMARY KEY (id), 
	FOREIGN KEY(user_id) REFERENCES user (id) ON DELETE CASCADE, 
	UNIQUE (code)
);
CREATE TABLE IF NOT EXISTS "user" (
	id INTEGER NOT NULL, 
	token VARCHAR NOT NULL, 
	username VARCHAR NOT NULL, 
	email VARCHAR, 
	code VARCHAR NOT NULL, 
	photo VARCHAR, 
	expires DATETIME, 
	server_id INTEGER, 
	identity_id INTEGER, 
	notes TEXT, 
	library_access_json TEXT, 
	raw_policies_json TEXT, 
	allow_downloads BOOLEAN, 
	allow_live_tv BOOLEAN, 
	allow_camera_upload BOOLEAN, 
	accessible_libraries TEXT, 
	is_admin BOOLEAN, 
	is_disabled BOOLEAN DEFAULT 0 NOT NULL, 
	created_at DATETIME DEFAULT (datetime('now')), is_ldap_user BOOLEAN DEFAULT '0' NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(server_id) REFERENCES media_server (id) ON DELETE CASCADE, 
	FOREIGN KEY(identity_id) REFERENCES identity (id) ON DELETE SET NULL
);
CREATE TABLE ldap_configuration (
	id INTEGER NOT NULL, 
	enabled BOOLEAN NOT NULL, 
	server_url VARCHAR NOT NULL, 
	use_tls BOOLEAN NOT NULL, 
	verify_cert BOOLEAN NOT NULL, 
	service_account_dn VARCHAR, 
	service_account_password_encrypted VARCHAR, 
	user_base_dn VARCHAR NOT NULL, 
	user_search_filter VARCHAR NOT NULL, 
	user_object_class VARCHAR NOT NULL, 
	username_attribute VARCHAR NOT NULL, 
	email_attribute VARCHAR NOT NULL, 
	group_base_dn VARCHAR, 
	group_object_class VARCHAR NOT NULL, 
	group_member_attribute VARCHAR NOT NULL, 
	admin_group_dn VARCHAR, 
	allow_admin_bind BOOLEAN NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, user_sync_filter VARCHAR, 
	PRIMARY KEY (id)
);
CREATE TABLE ldap_group (
	id INTEGER NOT NULL, 
	dn VARCHAR NOT NULL, 
	cn VARCHAR NOT NULL, 
	description VARCHAR, 
	enabled BOOLEAN NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (dn)
);
CREATE TABLE IF NOT EXISTS "admin_account" (
	id INTEGER NOT NULL, 
	username VARCHAR NOT NULL, 
	password_hash VARCHAR, 
	created_at DATETIME NOT NULL, 
	auth_source VARCHAR DEFAULT 'local' NOT NULL, 
	external_id VARCHAR, session_token VARCHAR, whats_new_seen VARCHAR, 
	PRIMARY KEY (id), 
	UNIQUE (username)
);
CREATE INDEX ix_activity_snapshot_timestamp ON activity_snapshot (timestamp);
CREATE INDEX ix_activity_snapshot_session_timestamp ON activity_snapshot (session_id, timestamp);
CREATE INDEX ix_historical_import_job_server_id ON historical_import_job (server_id);
CREATE INDEX ix_historical_import_job_status ON historical_import_job (status);
CREATE INDEX ix_historical_import_job_server_status ON historical_import_job (server_id, status);
CREATE INDEX ix_activity_session_server_id ON activity_session (server_id)
        ;
CREATE INDEX ix_activity_session_user_name ON activity_session (user_name)
        ;
CREATE INDEX ix_activity_session_started_at ON activity_session (started_at)
        ;
CREATE INDEX ix_activity_session_active ON activity_session (active)
        ;
CREATE INDEX ix_activity_session_session_id ON activity_session (session_id)
        ;
CREATE INDEX ix_activity_session_wizarr_user_id ON activity_session (wizarr_user_id)
        ;
CREATE INDEX ix_activity_session_wizarr_identity_id ON activity_session (wizarr_identity_id)
        ;
CREATE INDEX ix_activity_session_server_started ON activity_session (server_id, started_at)
        ;
CREATE INDEX ix_activity_session_user_started ON activity_session (user_name, started_at)
        ;
CREATE UNIQUE INDEX uq_expired_user_event ON expired_user (original_user_id, expired_at);
CREATE INDEX ix_user_server_email ON user (server_id, email);
CREATE INDEX ix_user_server_token ON user (server_id, token);
CREATE INDEX ix_user_server_lower_username ON user (server_id, lower(username));
CREATE INDEX ix_user_identity_id ON user (identity_id);
CREATE INDEX ix_invitation_code ON invitation (code);
CREATE INDEX ix_invitation_user_user_id ON invitation_user (user_id);
CREATE INDEX ix_activity_session_updated_at ON activity_session (updated_at);
CREATE INDEX ix_activity_session_reference_started ON activity_session (reference_id, started_at);
COMMIT;
