"""Adds the second batch of hook templates to hooks/library.yaml (run once).

Kept as a script so the additions are easy to review: each tuple is
(archetype, language, text, moments, intensity).
"""
from pathlib import Path

import yaml

A = "any"
CHASE, FAIL, WIN, GLITCH, NPC, STUNT, CRASH, FUNNY, RAGE, FIND = (
    "police_chase", "heist_fail", "heist_win", "glitch_or_bug", "npc_chaos", "stunt",
    "crash_or_explosion", "funny_reaction", "rage", "discovery_or_easter_egg")

NEW = [
    # ---- watch_what --------------------------------------------------------
    ("watch_what", "en", "Watch the moment {subject} realises", [FAIL, CRASH, FUNNY], 2),
    ("watch_what", "en", "Watch closely at {number} seconds", [GLITCH, FIND, NPC], 1),
    ("watch_what", "en", "Watch {subject} try to {action}", [A], 2),
    ("watch_what", "en", "Watch this {game} plan fall apart", [FAIL, CRASH, CHASE], 2),
    ("watch_what", "en", "Watch the background, not {subject}", [NPC, GLITCH, FIND], 1),
    ("watch_what", "en", "Just watch what {thing} does", [NPC, GLITCH], 1),
    ("watch_what", "en", "Watch how {subject} gets out of this", [CHASE, STUNT, WIN], 2),
    ("watch_what", "en", "Watch {subject}'s face when it happens", [FUNNY, RAGE, FIND], 2),
    ("watch_what", "hinglish", "Dekho {subject} ne kya kiya", [A], 2),
    ("watch_what", "hinglish", "{number} second pe dhyan dena", [GLITCH, FIND, NPC], 1),
    ("watch_what", "hinglish", "Dekho yeh plan kaise fail hua", [FAIL, CRASH, CHASE], 2),
    ("watch_what", "hinglish", "Peeche dekho, bhai ko nahi", [NPC, GLITCH, FIND], 1),
    ("watch_what", "hinglish", "Dekho bhai kaise bach ke nikla", [CHASE, STUNT, WIN], 2),
    ("watch_what", "hinglish", "Bhai ka face dekhna end mein", [FUNNY, RAGE, FIND], 2),
    ("watch_what", "hinglish", "Dekho {thing} ne kya kar diya", [NPC, GLITCH, CRASH], 2),
    ("watch_what", "hinglish", "Bas dekhte raho, maza aayega", [A], 1),
    ("watch_what", "hinglish", "Dekho {game} mein bhai ka jugaad", [STUNT, WIN, FIND], 2),
    ("watch_what", "hinglish", "Dhyan se dekho kya hota hai", [A], 1),
    ("watch_what", "hinglish", "Dekho jab bhai {action}", [A], 2),

    # ---- question --------------------------------------------------------------
    ("question", "en", "Could you have escaped this?", [CHASE, FAIL, CRASH], 2),
    ("question", "en", "What would you have done here?", [A], 1),
    ("question", "en", "Did {subject} deserve that?", [FAIL, RAGE, CRASH], 2),
    ("question", "en", "Is {game} too realistic now?", [NPC, CHASE, GLITCH], 2),
    ("question", "en", "Who else would have panicked?", [CHASE, FAIL, FUNNY], 1),
    ("question", "en", "Lucky or skilled? You decide", [STUNT, WIN, CHASE], 2),
    ("question", "en", "Why does this keep happening in {game}?", [GLITCH, NPC, RAGE], 2),
    ("question", "en", "How did nobody see that coming?", [CRASH, FAIL, NPC], 2),
    ("question", "hinglish", "Tum yahan se nikal paate?", [CHASE, FAIL, CRASH], 2),
    ("question", "hinglish", "Galti kiski thi, batao?", [CRASH, NPC, RAGE], 1),
    ("question", "hinglish", "Luck tha ya skill?", [STUNT, WIN, CHASE], 2),
    ("question", "hinglish", "{game} itna real kaise hai?", [NPC, CHASE, GLITCH], 2),
    ("question", "hinglish", "Kisi ne yeh socha tha?", [CRASH, FAIL, NPC], 2),
    ("question", "hinglish", "Bhai ko yeh milna chahiye tha?", [FAIL, RAGE, CRASH], 2),
    ("question", "hinglish", "Tum hote toh panic karte?", [CHASE, FAIL, FUNNY], 1),
    ("question", "hinglish", "Yeh {game} mein kyun hota hai?", [GLITCH, NPC, RAGE], 2),
    ("question", "hinglish", "Aisa tumhare saath bhi hua hai?", [A], 1),
    ("question", "hinglish", "Bhai ne sahi kiya ya galat?", [A], 1),
    ("question", "hinglish", "Iska koi logic hai kya?", [GLITCH, NPC, FUNNY], 2),

    # ---- challenge ---------------------------------------------------------------
    ("challenge", "en", "Bet you won't see this coming", [CRASH, NPC, GLITCH], 2),
    ("challenge", "en", "Try to guess what happens next", [A], 1),
    ("challenge", "en", "Pause at the right second if you can", [GLITCH, FIND, STUNT], 2),
    ("challenge", "en", "Nobody guesses the ending", [A], 2),
    ("challenge", "en", "Can you spot {thing} first?", [FIND, GLITCH, NPC], 1),
    ("challenge", "en", "Rate this escape from 1 to 10", [CHASE, STUNT, WIN], 1),
    ("challenge", "en", "Guess how many seconds {subject} survives", [CHASE, FAIL, CRASH], 2),
    ("challenge", "en", "Watch till the end, I dare you", [A], 2),
    ("challenge", "hinglish", "Ending guess karke dikhao", [A], 2),
    ("challenge", "hinglish", "Koi guess nahi kar payega", [A], 2),
    ("challenge", "hinglish", "Pehle {thing} dhoondh ke dikhao", [FIND, GLITCH, NPC], 1),
    ("challenge", "hinglish", "1 se 10 mein kitna doge?", [CHASE, STUNT, WIN], 1),
    ("challenge", "hinglish", "Bhai kitne second tikega?", [CHASE, FAIL, CRASH], 2),
    ("challenge", "hinglish", "End tak dekh ke dikhao", [A], 2),
    ("challenge", "hinglish", "Bina hase dekh ke dikhao", [FUNNY, NPC, GLITCH], 2),
    ("challenge", "hinglish", "Sahi second pe pause karo", [GLITCH, FIND, STUNT], 2),
    ("challenge", "hinglish", "Socho aage kya hoga", [A], 1),
    ("challenge", "hinglish", "Shart lagao, bhai bachega?", [CHASE, STUNT, FAIL], 2),
    ("challenge", "hinglish", "Galti pakdo bhai se pehle", [FAIL, CRASH], 1),

    # ---- stakes ---------------------------------------------------------------------
    ("stakes", "en", "{number} stars and one way out", [CHASE], 3),
    ("stakes", "en", "One wrong turn ends everything", [CHASE, STUNT, FAIL], 3),
    ("stakes", "en", "The whole heist depends on {subject}", [FAIL, WIN], 2),
    ("stakes", "en", "{subject} cannot afford to miss this", [STUNT, WIN, FAIL], 2),
    ("stakes", "en", "No respawn would save this", [CRASH, FAIL, STUNT], 2),
    ("stakes", "en", "Hours of grinding on the line", [FAIL, RAGE, WIN], 2),
    ("stakes", "en", "All or nothing for {subject}", [WIN, FAIL, STUNT], 3),
    ("stakes", "en", "This is the last chance", [A], 2),
    ("stakes", "hinglish", "Ek galat turn aur game over", [CHASE, STUNT, FAIL], 3),
    ("stakes", "hinglish", "Poora heist bhai pe tika hai", [FAIL, WIN], 2),
    ("stakes", "hinglish", "Ab ya kabhi nahi", [A], 3),
    ("stakes", "hinglish", "Ghanton ki mehnat daav pe hai", [FAIL, RAGE, WIN], 2),
    ("stakes", "hinglish", "{number} star aur ek hi rasta", [CHASE], 3),
    ("stakes", "hinglish", "Bas ek mauka bacha hai", [A], 2),
    ("stakes", "hinglish", "Yahan miss kiya toh khatam", [STUNT, WIN, FAIL], 2),
    ("stakes", "hinglish", "Sab kuch ya kuch nahi", [WIN, FAIL, STUNT], 3),
    ("stakes", "hinglish", "Simple kaam tha, phir bhi...", [FAIL, CRASH, RAGE], 1),
    ("stakes", "hinglish", "Bhai ki saari kamai daav pe", [FAIL, WIN, RAGE], 2),
    ("stakes", "hinglish", "Police peeche, raasta band", [CHASE], 3),

    # ---- disbelief --------------------------------------------------------------------
    ("disbelief", "en", "I can't believe this actually worked", [STUNT, WIN, GLITCH], 2),
    ("disbelief", "en", "{game} did NOT just do that", [GLITCH, NPC, CRASH], 3),
    ("disbelief", "en", "This has to be a bug", [GLITCH, NPC], 2),
    ("disbelief", "en", "Physics left the chat", [GLITCH, CRASH, STUNT], 2),
    ("disbelief", "en", "Rockstar did not plan for this", [GLITCH, STUNT, NPC], 2),
    ("disbelief", "en", "{subject} should not have survived that", [CRASH, CHASE, STUNT], 3),
    ("disbelief", "en", "Wait, how did that work?", [STUNT, GLITCH, WIN], 2),
    ("disbelief", "en", "The odds of this are insane", [STUNT, WIN, CRASH], 2),
    ("disbelief", "hinglish", "Yeh sach mein ho gaya?", [STUNT, WIN, GLITCH], 2),
    ("disbelief", "hinglish", "{game} ne yeh kya kar diya", [GLITCH, NPC, CRASH], 3),
    ("disbelief", "hinglish", "Pakka yeh bug hai", [GLITCH, NPC], 2),
    ("disbelief", "hinglish", "Physics ne chhutti le li", [GLITCH, CRASH, STUNT], 2),
    ("disbelief", "hinglish", "Bhai zinda kaise bach gaya?", [CRASH, CHASE, STUNT], 3),
    ("disbelief", "hinglish", "Ruko, yeh kaise hua?", [STUNT, GLITCH, WIN], 2),
    ("disbelief", "hinglish", "Aisa luck kisi ka nahi hota", [STUNT, WIN, CRASH], 2),
    ("disbelief", "hinglish", "Rockstar ne yeh socha bhi nahi hoga", [GLITCH, STUNT, NPC], 2),
    ("disbelief", "hinglish", "Aankhon pe yakeen nahi hua", [A], 2),
    ("disbelief", "hinglish", "Bhai ne impossible kar diya", [STUNT, WIN], 3),
    ("disbelief", "hinglish", "Yeh scene script nahi tha", [NPC, GLITCH, CRASH], 2),

    # ---- countdown ----------------------------------------------------------------------
    ("countdown", "en", "Keep watching, it gets worse", [FAIL, CRASH, CHASE], 2),
    ("countdown", "en", "The last {number} seconds are everything", [A], 2),
    ("countdown", "en", "Everything changes in {number} seconds", [A], 2),
    ("countdown", "en", "Don't skip the ending", [A], 1),
    ("countdown", "en", "It goes wrong right... about... now", [FAIL, CRASH], 2),
    ("countdown", "en", "Give it {number} seconds", [A], 1),
    ("countdown", "en", "Wait for the final turn", [CHASE, STUNT], 2),
    ("countdown", "en", "The ending is the best part", [A], 1),
    ("countdown", "hinglish", "End mat chhodna", [A], 1),
    ("countdown", "hinglish", "Aakhri {number} second sabse best", [A], 2),
    ("countdown", "hinglish", "{number} second mein sab badal gaya", [A], 2),
    ("countdown", "hinglish", "Dekhte raho, aur bura hoga", [FAIL, CRASH, CHASE], 2),
    ("countdown", "hinglish", "Bas {number} second ruko", [A], 1),
    ("countdown", "hinglish", "Aakhri turn ka wait karo", [CHASE, STUNT], 2),
    ("countdown", "hinglish", "Ending sabse mast hai", [A], 1),
    ("countdown", "hinglish", "Abhi kuch hone wala hai", [A], 1),
    ("countdown", "hinglish", "Thoda ruko, twist aa raha hai", [A], 2),
    ("countdown", "hinglish", "Last mein dekhna kya hota hai", [A], 1),
    ("countdown", "hinglish", "Ek second mein game palat gaya", [WIN, FAIL, CRASH], 2),

    # ---- storytime ------------------------------------------------------------------------
    ("storytime", "en", "Day one in {game} and this happens", [A], 2),
    ("storytime", "en", "{subject} was so close to pulling it off", [FAIL, WIN, CHASE], 2),
    ("storytime", "en", "It was going perfectly until {thing}", [FAIL, CRASH, NPC], 2),
    ("storytime", "en", "{subject} had a plan. {game} had other plans", [FAIL, GLITCH, NPC], 2),
    ("storytime", "en", "The getaway started so well", [CHASE, FAIL], 1),
    ("storytime", "en", "Five minutes earlier, everything was fine", [CRASH, FAIL, RAGE], 1),
    ("storytime", "en", "One small mistake, one huge disaster", [FAIL, CRASH], 2),
    ("storytime", "en", "{subject} just wanted a quiet drive", [CHASE, CRASH, NPC], 1),
    ("storytime", "hinglish", "{game} ka pehla din aur yeh ho gaya", [A], 2),
    ("storytime", "hinglish", "Sab perfect chal raha tha, phir...", [FAIL, CRASH, NPC], 2),
    ("storytime", "hinglish", "Bhai bas jeetne hi wala tha", [FAIL, WIN, CHASE], 2),
    ("storytime", "hinglish", "Plan bhai ka, twist {game} ka", [FAIL, GLITCH, NPC], 2),
    ("storytime", "hinglish", "Getaway ki shuruaat mast thi", [CHASE, FAIL], 1),
    ("storytime", "hinglish", "Paanch minute pehle sab theek tha", [CRASH, FAIL, RAGE], 1),
    ("storytime", "hinglish", "Choti si galti, bada nuksaan", [FAIL, CRASH], 2),
    ("storytime", "hinglish", "Bhai bas ghoomne nikla tha", [CHASE, CRASH, NPC], 1),
    ("storytime", "hinglish", "Mission easy tha, bhai ne mushkil bana diya", [FAIL, FUNNY], 2),
    ("storytime", "hinglish", "Shuru mein sab normal tha", [A], 1),
    ("storytime", "hinglish", "Bhai ka sapna aur {game} ki reality", [FAIL, GLITCH, FUNNY], 2),

    # ---- relatable ------------------------------------------------------------------------
    ("relatable", "en", "Tell me you play {game} without telling me", [A], 1),
    ("relatable", "en", "POV: you finally get a getaway car", [CHASE, STUNT], 1),
    ("relatable", "en", "Every heist crew has this guy", [FAIL, FUNNY, NPC], 2),
    ("relatable", "en", "My plans vs reality in {game}", [FAIL, CRASH, RAGE], 1),
    ("relatable", "en", "Me pretending I meant to do that", [FAIL, STUNT, FUNNY], 1),
    ("relatable", "en", "When the cops spawn out of nowhere", [CHASE], 2),
    ("relatable", "en", "Nobody drives normally in {game}", [CRASH, NPC, CHASE], 1),
    ("relatable", "en", "This is why I can't have nice cars", [CRASH, FAIL], 1),
    ("relatable", "hinglish", "Har {game} player ki kahani", [A], 1),
    ("relatable", "hinglish", "Mere plan vs {game} ki reality", [FAIL, CRASH, RAGE], 1),
    ("relatable", "hinglish", "Har heist mein ek aisa banda", [FAIL, FUNNY, NPC], 2),
    ("relatable", "hinglish", "Jab police kahin se bhi aa jaye", [CHASE], 2),
    ("relatable", "hinglish", "{game} mein koi normal drive nahi karta", [CRASH, NPC, CHASE], 1),
    ("relatable", "hinglish", "Isliye meri gaadi kabhi bachti nahi", [CRASH, FAIL], 1),
    ("relatable", "hinglish", "Aisa dikhana jaise plan yahi tha", [FAIL, STUNT, FUNNY], 1),
    ("relatable", "hinglish", "Dost ke saath {game} khelne ka result", [FUNNY, FAIL, NPC], 2),
    ("relatable", "hinglish", "Pehli baar {game} khelte hue main", [A], 1),
    ("relatable", "hinglish", "Har Indian gamer ne yeh kiya hai", [A], 1),
    ("relatable", "hinglish", "Mummy ke aate hi game band", [FUNNY], 1),

    # ---- reveal -----------------------------------------------------------------------------
    ("reveal", "en", "Most players never notice this", [FIND, GLITCH, NPC], 1),
    ("reveal", "en", "{game} hides this on purpose", [FIND], 1),
    ("reveal", "en", "I didn't know {thing} could do this", [FIND, GLITCH, NPC], 2),
    ("reveal", "en", "The secret {game} doesn't tell you", [FIND, GLITCH], 2),
    ("reveal", "en", "This changes how you play {game}", [FIND, STUNT, WIN], 2),
    ("reveal", "en", "{subject} found a trick nobody uses", [FIND, STUNT, WIN], 2),
    ("reveal", "en", "Look closer at {thing}", [FIND, GLITCH, NPC], 1),
    ("reveal", "en", "First time anyone has shown this", [FIND], 2),
    ("reveal", "hinglish", "Zyada log yeh notice nahi karte", [FIND, GLITCH, NPC], 1),
    ("reveal", "hinglish", "{game} ka yeh secret pata hai?", [FIND, GLITCH], 2),
    ("reveal", "hinglish", "Mujhe nahi pata tha {thing} yeh kar sakta hai", [FIND, GLITCH, NPC], 2),
    ("reveal", "hinglish", "Isse game khelne ka tareeka badal jayega", [FIND, STUNT, WIN], 2),
    ("reveal", "hinglish", "Bhai ne aisa trick nikala", [FIND, STUNT, WIN], 2),
    ("reveal", "hinglish", "{thing} ko dhyan se dekho", [FIND, GLITCH, NPC], 1),
    ("reveal", "hinglish", "Pehli baar koi yeh dikha raha hai", [FIND], 2),
    ("reveal", "hinglish", "{game} ne yeh chhupa ke rakha tha", [FIND], 1),
    ("reveal", "hinglish", "Yeh hidden cheez kisi ko nahi pata", [FIND, GLITCH], 1),
    ("reveal", "hinglish", "Asli trick end mein hai", [FIND, STUNT, WIN], 2),
    ("reveal", "hinglish", "Iske baare mein koi baat nahi karta", [FIND, GLITCH, NPC], 1),

    # ---- contrarian -------------------------------------------------------------------------
    ("contrarian", "en", "{game} NPCs are smarter than players", [NPC, CHASE], 2),
    ("contrarian", "en", "Hot take: {thing} is the real villain", [NPC, CRASH, GLITCH], 2),
    ("contrarian", "en", "The cops in {game} are unbeatable", [CHASE], 2),
    ("contrarian", "en", "Nobody talks about how broken {thing} is", [GLITCH, NPC], 2),
    ("contrarian", "en", "This is the best car in {game}, fight me", [STUNT, WIN, CHASE], 2),
    ("contrarian", "en", "Heists are easier than everyone says", [WIN, FAIL], 2),
    ("contrarian", "en", "{game} is secretly a comedy", [FUNNY, NPC, GLITCH], 1),
    ("contrarian", "en", "Stealth is pointless in {game}", [FAIL, CHASE, RAGE], 2),
    ("contrarian", "hinglish", "{game} ke NPC player se smart hain", [NPC, CHASE], 2),
    ("contrarian", "hinglish", "{game} ki police se koi nahi bach sakta", [CHASE], 2),
    ("contrarian", "hinglish", "Asli villain toh {thing} hai", [NPC, CRASH, GLITCH], 2),
    ("contrarian", "hinglish", "{thing} kitna broken hai, koi nahi bolta", [GLITCH, NPC], 2),
    ("contrarian", "hinglish", "Yeh {game} ki best gaadi hai", [STUNT, WIN, CHASE], 2),
    ("contrarian", "hinglish", "Heist utna mushkil nahi jitna lagta hai", [WIN, FAIL], 2),
    ("contrarian", "hinglish", "{game} asal mein comedy game hai", [FUNNY, NPC, GLITCH], 1),
    ("contrarian", "hinglish", "{game} mein stealth bekaar hai", [FAIL, CHASE, RAGE], 2),
    ("contrarian", "hinglish", "Unpopular opinion: yeh mission sabse mast hai", [WIN, STUNT], 1),
    ("contrarian", "hinglish", "Iss game mein rules sirf NPC ke liye hain", [NPC, CHASE, FUNNY], 2),
    ("contrarian", "hinglish", "Sach bolun toh galti police ki thi", [CHASE, CRASH, FUNNY], 2),

    # ---- reaction -----------------------------------------------------------------------------
    ("reaction", "en", "{subject}'s reaction is priceless", [FUNNY, RAGE, FIND], 2),
    ("reaction", "en", "Listen to {subject} when it happens", [FUNNY, RAGE, CRASH], 2),
    ("reaction", "en", "That silence says everything", [FAIL, RAGE, CRASH], 1),
    ("reaction", "en", "{subject} really thought it would work", [FAIL, FUNNY, STUNT], 2),
    ("reaction", "en", "The scream at the end is real", [FUNNY, RAGE, CRASH, CHASE], 3),
    ("reaction", "en", "Chat lost it after this", [FUNNY, CRASH, FAIL, NPC], 2),
    ("reaction", "en", "{subject} could not stop laughing", [FUNNY, NPC, GLITCH], 2),
    ("reaction", "en", "Wait for the 'NO WAY'", [STUNT, WIN, CRASH, FIND], 2),
    ("reaction", "hinglish", "Bhai ka reaction priceless hai", [FUNNY, RAGE, FIND], 2),
    ("reaction", "hinglish", "Awaaz on karo, reaction suno", [FUNNY, RAGE, CRASH], 2),
    ("reaction", "hinglish", "Woh chuppi sab bata deti hai", [FAIL, RAGE, CRASH], 1),
    ("reaction", "hinglish", "Bhai ko laga kaam ho jayega", [FAIL, FUNNY, STUNT], 2),
    ("reaction", "hinglish", "End wali cheekh asli hai", [FUNNY, RAGE, CRASH, CHASE], 3),
    ("reaction", "hinglish", "Iske baad chat pagal ho gaya", [FUNNY, CRASH, FAIL, NPC], 2),
    ("reaction", "hinglish", "Bhai ki hasi nahi ruki", [FUNNY, NPC, GLITCH], 2),
    ("reaction", "hinglish", "'Nahi yaar' wale moment ka wait karo", [STUNT, WIN, CRASH, FIND], 2),
    ("reaction", "hinglish", "Bhai ka gussa dekhne layak hai", [RAGE], 3),
    ("reaction", "hinglish", "Bhai shock mein chala gaya", [CRASH, FIND, GLITCH], 2),
    ("reaction", "hinglish", "Iske baad bhai ne controller rakh diya", [RAGE, FAIL], 2),
]

PREFIX = {"watch_what": "ww", "question": "q", "challenge": "ch", "stakes": "st", "disbelief": "db",
          "countdown": "cd", "storytime": "sy", "relatable": "rl", "reveal": "rv", "contrarian": "ct",
          "reaction": "rc"}


def main() -> None:
    path = Path(__file__).resolve().parents[1] / "hooks" / "library.yaml"
    text = path.read_text(encoding="utf-8")
    existing = yaml.safe_load(text)["templates"]
    ids = {t["id"] for t in existing}
    texts = {t["text"].lower() for t in existing}
    lines = ["", "  # ==== batch 2 (added by tools/hooks_extra.py) ===="]
    added = 0
    for archetype, lang, hook, moments, intensity in NEW:
        if hook.lower() in texts:
            continue
        short = "en" if lang == "en" else "hi"
        n = 1
        while f"{PREFIX[archetype]}_{short}_{n}" in ids:
            n += 1
        new_id = f"{PREFIX[archetype]}_{short}_{n}"
        ids.add(new_id)
        texts.add(hook.lower())
        quoted = '"' + hook.replace('"', '\\"') + '"'
        lines.append(f"  - {{id: {new_id}, archetype: {archetype}, lang: {lang}, text: {quoted}, "
                     f"moments: [{', '.join(moments)}], intensity: {intensity}}}")
        added += 1
    if added:
        path.write_text(text.rstrip("\n") + "\n" + "\n".join(lines) + "\n", encoding="utf-8")
    print(f"added {added} templates ({len(existing) + added} total)")


if __name__ == "__main__":
    main()
