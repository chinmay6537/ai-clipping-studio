# Playbook: daily routine and posting rules

The goal: a few excellent clips per day per account set, posted at good times, with
zero rejected campaign submissions and zero account warnings.

## Before you start

- [ ] Run `python -m clipstudio doctor` until it shows no FAIL lines.
- [ ] Create the accounts by hand: one per platform per language (max 8), same handle everywhere,
      real profile picture, a clear niche bio (e.g. "Best gaming stream moments, daily"). Use them like a normal person
      for a few days (browse, like, follow a few creators) before the first post.
- [ ] Join the campaigns you want (Whop Content Rewards etc.) and enter each brief in the dashboard
      **Campaigns** tab: streamers, required tags/text, allowed platforms, length rules.
- [ ] Put campaign streamers on `watch.watchlist` in `config.yaml` so they are watched first.
- [ ] Pick your lane: leave `watch.categories: ["*"]` for any stream, or list the games your channels cover
      (one clear niche per channel grows faster), or use `--profile <game>` for a single game.
- [ ] Do one full dry run: `run` for an hour on GTA V, approve one clip, post it to a private/test
      account from the export pack, mark it posted.

## Daily routine

| Time (IST) | What |
|---|---|
| Morning | Start `python -m clipstudio run` (and `caffeinate -i`). Check the **Streams** tab: streams recording, chat connected. |
| Every 1-2 hours | Review the queue on your phone (dashboard, or the Telegram bot's buttons). Watch each clip once. Approve only clips you would watch to the end yourself. |
| When approving | Switch hooks (1-3) if the first one doesn't fit; use Quick fix to cut a slow start, or switch the layout to "Follow the action" when the gameplay looks too small. Reject with a reason (it trains the system). |
| Evening (Hindi set) | Post Hinglish clips 7-11 pm IST. |
| Late night / early morning (English set) | Post English clips for US/UK evenings (roughly 11 pm - 7 am IST). |
| When a post is due | Open the **Post queue** tab (the header shows how many are due), copy the caption, post from the app, paste the link into **Mark posted**. If a slot is at an awkward hour (English slots are US/UK evenings = late night / early morning in India), upload earlier and use the platform's own "Schedule" option. |
| After posting | Submit campaign clips on the campaign page right away. |
| 2-3 days after posting | Copy each post's numbers (views, viewed vs swiped / 3-sec hold, average % viewed) into the **Insights** tab. |
| Once a week | Read **Insights -> Suggestions** and press **Apply** if they make sense (it changes hook weights, pickiness and clip length; restart the studio afterwards). |
| End of day | Glance at what got approved vs rejected and why, and at the **Dropped** tab: if the critic keeps dropping clips you would have posted, lower `qa.critic_min_score` a little. |

## Posting rules (account safety = money safety)

- The scheduler enforces these for you: at most `publish.daily_cap` (3) posts per platform per account
  per day, at least 2.5 hours apart, 1 a day for the first 10 days of a new account. Post at the times
  it gives you rather than all at once.
- First 1-2 weeks on a new account: post by hand from the phone app.
- TikTok: always upload in the app (drafts / native posting). Adding a trending sound at low volume is fine.
- Never post the same file to two accounts on the same platform. The Hinglish and English sets each
  get their own edit (different hook, voice, captions).
- If the clip has an AI voice, turn on the platform's AI-content label (the checklist in each export
  pack reminds you).
- Always keep the streamer credit. If a streamer asks you to stop, add them to `watch.blocklist` and
  delete their clips.
- No bots, no bought views or engagement, no follow/unfollow tricks - ever.

## If an account gets a warning or limited reach

1. Press **Pause** on that account in the **Accounts** tab (its queued posts are held; other accounts continue).
2. Read the exact reason in the platform's notification / account status page.
3. Remove the post if it was flagged for reused/unoriginal content or copyright.
4. Wait 3-7 days before posting again, then restart at 1 post/day with your strongest, most-edited clips.
5. For campaigns: tell the campaign owner if a submitted post was removed - don't resubmit it elsewhere.

## Quick fixes for common problems

| Problem | Fix |
|---|---|
| Too few clips | Lower `detect.threshold` a little (e.g. 3.0 -> 2.6), or add busier streams. |
| Too many bad clips | Raise `detect.min_virality` (e.g. 60 -> 70). |
| Hooks feel samey | Reject with "hook doesn't fit"; the rotation memory blocks reused wording for 14 days. |
| Disk filling up | `python -m clipstudio cleanup`; shorten the ages under `storage:`; lower `watch.max_streams`. |
| Critic drops too much / too little | Adjust `qa.critic_min_score` (default 7.0). |
| AI spend near the cap | Fine - the cap protects the budget. Raise `llm.daily_cap_usd` only if clip quality is worth it. |
