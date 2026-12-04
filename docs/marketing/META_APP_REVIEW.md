# Meta App Review: Advanced Access for buyer DMs

Status: draft 2026-12-04, not submitted. Submitting, accepting terms and business
verification are Watson's clicks. Builds on `PHASE5_PLAN.md`.

## Why we need it

Step 0 (2026-12-04): a DM from an account with no role on the app reached the Page
(visible in Business Suite) but `/{page}/conversations` returned 0 threads in every
folder. The token has the scopes; with **Standard Access** the API only returns
conversations with people who hold a role on the app. Real buyers need **Advanced
Access**.

## What to request

| Permission | Access | Why |
|---|---|---|
| `pages_messaging` | Advanced | Read buyer DMs to the babyReShop KE Page; send a staff-approved reply inside the 24-hour window (step 5b). |
| `instagram_manage_messages` | Advanced | The same for DMs to @babyreshopke on Instagram. |
| `pages_show_list`, `instagram_basic`, `business_management`, `pages_read_engagement` | Advanced (only if the form requires it as a dependency) | Find the Page and its linked Instagram account. |

Not requested: `pages_manage_metadata` (only for webhooks, step 5e), anything for
ads or for other people's Pages.

## Prerequisites (check before submitting)

- [ ] Business verification complete for the business that owns the app
      (App dashboard → Settings → Basic → Verification).
- [ ] App settings → Basic: privacy policy URL
      `https://ndethi.github.io/baby-arb-ke/site/privacy.html` (the **Instagram and
      Facebook messages** section must be live first: merge the 5a PR), terms URL
      `…/site/terms.html`, app icon 1024×1024 (`data/cache/tiktok_review/babyreshop_icon_1024.png`
      works), category **Shopping**, a contact email.
- [ ] Data deletion: "Data deletion instructions URL" → the privacy page (it says how to
      ask for deletion; staff run `/inbox forget <#>`).
- [ ] App mode switched to **Live** (needed for Advanced Access to take effect).
- [ ] Data Use Checkup / Data handling questions answered (below).
- [ ] 5a merged and `INBOX_ENABLED=true`, so the screencast shows the real flow with a
      role-holder test account.

## Use-case text (paste per permission)

### pages_messaging

> babyReShop KE is a small second-hand baby goods shop in Nairobi, Kenya. We post
> items for sale on our Facebook Page and Instagram, and buyers message us to ask
> whether an item is still available, its price, and where to pick it up.
>
> Our app is an internal staff tool, used only by the shop's two staff members. It
> reads new messages sent to our own Page and shows each conversation to staff in a
> private Telegram group, with the listing the buyer is asking about (we match the
> item code in the message, for example "P-0005", against our own stock records).
> Staff can then answer quickly. In the next release, staff can send a reply from the
> same group with one tap: a reply is sent only when a staff member taps Send, only
> to a person who messaged us first, and only within the 24-hour messaging window.
> The app never starts conversations, never sends promotional or bulk messages, and
> does not use message tags.
>
> We store the sender's public name or username, the message text and time, and the
> item code. Message text is deleted after 60 days, and a buyer can ask for deletion
> at any time. We do not store attachments, do not share data with third parties,
> and only access messages sent to our own Page.

### instagram_manage_messages

> Same use as pages_messaging, for direct messages to our own Instagram professional
> account @babyreshopke, which is linked to our Facebook Page. The app reads buyer
> DMs about items we have posted and shows them to our two staff members in a
> private staff chat with the matching listing. Replies (next release) are sent only
> when a staff member taps Send, only inside a conversation the buyer started, and
> only within 24 hours of the buyer's last message. No automated outreach, no bulk
> or promotional messages. Text is deleted after 60 days; buyers can ask for earlier
> deletion. We only access our own account's messages.

## Reviewer instructions (the "how to test" box)

> This is an internal tool with no public login; its interface is a private
> Telegram group used by our staff, so the screencast shows the full flow.
>
> 1. A test Instagram account sends "is P-0005 available?" to @babyreshopke.
> 2. Within 2 minutes the app reads the conversation via the Instagram Messaging API
>    and posts a card in the staff Telegram group: the sender's username, the listing
>    (P-0005, title, price, status) and the message.
> 3. Staff reply in the Instagram app (or, in the next release, tap Send on the
>    card); the card updates to show the reply.
> 4. Staff tap "Done" when the conversation is handled. `/inbox` lists open threads.
> 5. The same flow is shown for a message to the babyReShop KE Facebook Page.
>
> Steps 1-5 use only our own Page and Instagram account.

## Screencast script (about 2 minutes, no audio needed, English captions)

Record phone and Mac side by side like the TikTok demo, with the Mac cropped to the
Telegram window. Mask the bookmarks bar, other chats and any token.

1. **0:00** Caption "babyReShop KE staff tool: buyer DMs to staff chat". Show the
   @babyreshopke Instagram profile and a P-0005 post.
2. **0:10** From the role-holder test account, DM "is P-0005 available?".
3. **0:20** Telegram ops group: the card appears (≤ 2 min; cut the wait). Hold on
   the card so the username, listing line and message are readable.
4. **0:40** Reply in the Instagram app as the shop: "Yes, KES 4,500, pickup …". The
   card updates with 🏪 and the reply.
5. **1:00** Tap ✅ Done; the card shows done. Send `/inbox`: "No open DM threads".
6. **1:15** Repeat steps 2-3 on the Facebook Page via Messenger.
7. **1:40** Caption: "Text deleted after 60 days · replies only by staff, only in
   conversations the buyer started, only within 24 h". Show the privacy page
   messages section.

If 5b (tap to send) is built before submission, re-record steps 4-5 with the
**Send** button instead of the app. The review then matches what will run.

## Data handling answers

| Question | Answer |
|---|---|
| Who processes the data? | Only babyReShop KE (no data processors besides Meta and Telegram, which carries the staff chat). |
| Where is it stored? | SQLite on the shop's own computer in Kenya; not in the cloud. |
| Retention | Message text 60 days; counts kept. Names cleared on request. |
| Shared or sold? | Never. |
| Used for ads or profiling? | No. |
| Deletion requests | Buyer asks in the chat; staff run `/inbox forget <#>` within 7 days. |
| Security | Credentials only in a gitignored `.env`; requests signed with appsecret_proof; only allow-listed staff and the ops chat can see cards. |

## After approval

1. Re-run the step 0 probe (counts only). A non-role DM should now appear.
2. Keep `INBOX_ENABLED=true`; no restart needed beyond the usual one.
3. Record the decision and date in `PHASE5_PLAN.md` and continue with 5b.

## If it's rejected

Read the reviewer's note, fix the specific point (usually the screencast or the
privacy page), and resubmit. Meanwhile 5a and 5b keep working for role-holder
accounts, which is enough to build and test everything.
