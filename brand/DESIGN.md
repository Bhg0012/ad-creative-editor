# Design notes from references

What the references Bruce likes have in common, and what the engine adopted. Updated whenever a
file lands in `brand/references/`. Media is not in git; the notes are.

## Reference 1 (2026-11-06): creator ad for an AI short-form editor, 30 s, 9:16, Instagram

Measured: 30.3 s, one real cut (at 20.5 s), -14.4 LUFS integrated, loudness range 4 LU (very even).
Visual change arrives every 1 to 1.5 s from the screen content, not from cuts.

What it does:
- **The screen is the set.** A dark product UI fills the frame; the presenter sits bottom right, head and
  shoulders, mic in hand, cut out from his background, same position for 20 s. The UI itself changes
  (progress 4% to 99%, panels, a phone mockup) and that is the pattern interrupt. Last 10 s: a bright
  white web page with the presenter in the same spot. Two "sets" total.
- **Captions:** ALL CAPS, one line, 3 to 4 words per page, condensed heavy sans, white with a thin black
  stroke and a drop shadow, placed at about 62% of the frame height. One word per page sits in a solid
  red-orange box with a small corner radius. No pill, no bounce.
- **Hook:** no separate hook card. The first frame is the product's own title block ("Raw clip in.
  Finished short out." with an italic serif accent) with the first caption page over the presenter.
- **Graphics:** almost none beyond the UI. No lower third, no logo, no animated cards. One accent color.
- **CTA:** the destination page itself on screen for the last third, presenter pointing at it.
- **Sound:** voice only, tightly compressed, no audible music bed.

Adopted:
- Caption style `box` (`captions.style: box`): ALL CAPS, 3 to 4 words, key word in a solid accent box
  with a small radius, stroke plus shadow. `captions.font_name` can point at a condensed face in
  `brand/fonts/` (Anton or Bebas Neue, both Open Font License) when a batch wants that look.
- `speaker_inset` on a B-roll entry: the screen recording or screenshot fills the frame and the speaker
  stays in a rounded, shadowed inset in a corner, taken from the A-roll so lip sync is untouched.
  Default 40% wide, lower right, bottom edge 10% off the frame bottom, so the face sits near 60% height
  and captions overlap the inset's lower left the way the reference does.
- Rounded corners and a soft shadow on every video inset (no hard white border).
- Rule for the beat map: when the mechanism is a screen, let the screen be the set for that beat and
  keep the speaker in the inset; change what is on the screen every 1 to 2 s instead of cutting.

Not adopted:
- Background removal of the presenter (would need a matting model; a rounded inset gets most of the
  effect without the halo risk). Revisit if two more references do it.
- Dropping the hook card. For cold local traffic the text hook on frame 1 still earns its place; the
  reference is for a warm audience that knows the presenter.

## Reference 2 (2026-11-09): "Claude edited this whole video", 98 s, 9:16, Instagram

Measured: 98 s, 19 real cuts (median shot 3.7 s), but a visible change about every 0.3 s in the first
minute, -14.1 LUFS, loudness range 4.4 LU.

What it does:
- **Hook (0-3 s):** presenter full frame, two-line ALL CAPS headline in a white box with black text,
  upper third. No other graphic.
- **Meta-shot:** most of the video is the presenter's own monitor filmed handheld with a phone, showing his
  edited reel playing inside a review app. The handheld drift is what makes the frame move every 0.3 s.
  That is a filming choice (record your screen with the phone instead of a screen capture), not an edit.
- **Graphics inside the reel, one per idea, 2-4 s each, all on the same dark-card system with one orange:**
  numbered step pills ("03 GIVE IT A STYLE"); big counters with commas and thumbnails under them
  ("4,095,186 VIEWS"); a grid of frame thumbnails with a count headline ("20 CUTS FOUND"); a before/after
  with a red "DEAD SPACE" pill, a green waveform and "12.5s -> 4.9s" struck through; percentage stat
  cards with screenshots; word-box labels ("THE MOTION GRAPHICS", each word in a white box, one orange);
  a chip grid of sound names; a card titled "ElevenLabs - Music"; screenshots and repo pages with a
  highlight; corner brackets with a "RAW FOOTAGE" tag and a running timecode.
- **Captions:** only the white-box hook; the graphics carry the text after that.
- **Sound:** a pop or click on every graphic; music bed low; voice compressed.

Adopted (all in `tools/plates/`, usable from the EDL `plates:` list):
- `step` (number pill), `grid` (thumbnails pulled from a clip plus "N cuts found" style headline),
  `before_after` (pill label, waveform, struck-through old value, green new value), `chips` (grid of
  short words with sub-labels), `frame_label` (corner brackets, REC dot, timecode), `label` with
  `variant: boxes` (each word boxed, `*word*` in accent), `stat` now counts up with thousands separators
  and takes `thumbs`, hook takes `hook_variant: light` and `hook_uppercase: true`.
- `tools/capture.py`: screenshots or scroll-through videos of web pages (your site, a Google Business
  Profile, a review page) as B-roll, phone or desktop viewport.
- Shot list note: filming your own screen with the phone is a legitimate B-roll technique; the engine
  treats it as A-roll or B-roll like any clip.
- Sound effects set extended with thud, swipe, sub.

Not adopted: generative music (bring a licensed bed; the engine ducks whatever you give it).

## Reference 3 (2026-11-09): "Claude Code edited this entire video", 82 s, 9:16

Measured by eye and by `tools/reference.py`: 82 s, 16 hard cuts (median shot about 5 s), but the frame
changes every 0.4 to 0.8 s because the graphics stage keeps moving while the speaker holds still.

What it does:
- **Framing grammar:** the speaker is not full frame. He sits in a band across the bottom 40-45% of the
  frame; the top 55-60% is a dark navy "stage" with a faint grid and a soft brand glow. Graphics live on
  the stage, never on his face, so nothing ever covers the mouth and captions never fight a card.
- **Stage graphics, one per idea:** numbered cards ("01 Scripting", "02 Editing"), wireframe-style
  diagrams (boxes and arrows for the sub-agent fan-out), a single giant word or number that takes the
  whole frame for a beat ("600 million tokens"), a struck-through list with the real answer below it, a
  thin progress bar across the top for the whole video, screenshots with a stamp ("LIVE", "RAW") and a
  highlighted band over the line that matters, waveform annotations for "dead space".
- **Captions:** one to two words per page, large, white, the spoken word in a pill; pain and cost words in
  red, win words in green. No ALL CAPS.
- **Motion:** quick 1.07x punches on key words (zoom in over about 0.15 s, back over 0.35 s), no whooshes;
  a soft pop or click per graphic, a low thud under the full-frame takeover.
- **Sound:** music bed low, voice clean, no music hit on the end card.

Adopted (all usable from the EDL, see `scripts-and-editing.md`):
- `layout: split` on any clip: the speaker drops into the bottom band over a brand `backdrop` plate and
  graphics with `position: stage` land centred in the open stage above him.
- `progress_bar: true`: a thin brand-gradient bar across the top for the whole ad (a retention device
  that tells the viewer the ad is short).
- `punches: [t, t]`: quick zoom punches on key-word times.
- Plates `takeover` (one giant word or number, full frame, with a sub line), `strike` (list struck
  through one by one, then the answer), `progress`, `backdrop`; `pip` stills take `stamp` ("LIVE") and
  `highlight: {x, y, w, h}` for a highlighted band over a screenshot line.
- Caption sentiment: `captions.keywords_neg` (red) and `captions.keywords_pos` (green) in `config.yaml`
  or per EDL (`caption_keywords_neg/pos`).
- Whooshes removed from the default entrance sounds; pops and clicks only, thud for the takeover.

Not adopted: his cards are up 4-6 s because the video is 82 s long; in a 30-45 s ad a stage card is up
2-3 s. Keep the one-graphic-per-idea rule from reference 2.

## Lessons from the mrpaidsocial "video editor agent" repo (2026-11-09)

Read in full (README, ARCHITECTURE, skills for pipeline, branded edit, QA, image overlays, reel recut,
EDL tightening, sound design, style clone, variants, hook variations). What moved into this engine:

| Repo practice | Here | Why |
|---|---|---|
| Caption the SOURCE transcript through the cut, never re-whisper the cut | `tools/render.py <edl> --captions source` maps the raw takes' `words.json` through the clip map | Whisper on a concatenated cut drifts late and merges retakes; the source timings are exact |
| Transcribe multi-take raws per pause-separated take | `tools/transcribe.py --split` | Continuous audio hides the stumble between two attempts at the same line |
| Butt-splice click check and repeated-word check at every seam | `tools/qa.py`: "no clicks at cuts", "no repeated words across cuts" | The two most common tells of a machine cut |
| RMS lull scan under the silence threshold | `tools/qa.py`: "no breathy lulls over 0.5s" | Breathy -30 dB stretches pass silencedetect and still read as dead air |
| Framing grammar (speaker panel plus graphics stage) | `layout: split`, `position: stage`, `backdrop` plate | Graphics never touch the face; the stage is a designed space, not a sticker on footage |
| Zoom punches, progress bar, takeover, strike, stamp, highlight | EDL keys and plates above | The retention devices that make a talking head feel edited |
| Sentiment caption colours | `keywords_neg` red, `keywords_pos` green | One more layer of meaning without more words |
| Whoosh only when something crosses the frame | `ENTRANCE_SFX` map: pops, clicks, thud | Whooshes on pops are the loudest "AI edit" tell |
| Timestamped review notes | `tools/review.py` "Stamp time" button drops the player time into the notes box | Notes land as "12.4s: card too late", which maps straight to an EDL change |
| Short GOP on drafts | proxies render with a 1 s keyframe interval | Scrubbing a draft in the review page is frame-accurate |
| Measure references as numbers | `tools/reference.py` writes cuts, change events per second by hook/body/CTA, loudness, music-bed guess, sheets and frames | "Copy the style" becomes a spec, not a vibe |
| Every revision is a new file, never overwrite | EDL versions `_v2`, `_v3` and exports keep their name | You can go back, and QA can diff |

Deliberately not adopted: HyperFrames or Remotion as a dependency (our HTML plates already render in the
same headless Chromium with zero Node), ElevenLabs music and voice (bring licensed audio, the engine
ducks it), a web canvas editor, CapCut export, AI-generated B-roll (compliance and the "no inkling this
is AI" brief), AVFoundation probing (ffprobe does it everywhere).

## Reference 4 (2026-11-10): "cute, fun, modern" creator ad, 70 s, 9:16

Measured with `tools/reference.py`: 70 s, 13 hard cuts (two camera framings alternate, full body and
medium), 0.41 visual changes per second, voice only with no music bed, true peak +1.8 dBTP (clipped;
do not copy that). The feeling Bruce liked comes from six things, none of them the subject matter:

What it does:
- **Hook title, no box:** three stacked lines on the footage in white with a soft shadow: a small
  kicker ("Building a"), the big line ("Fake Money Manager"), a medium sub line ("with Grok Bot").
  Up for the first 3 s while the one-word captions sit low over the chest.
- **One word per caption page**, sentence case, white, heavy rounded sans, soft shadow, no box, no
  outline. After the hook the caption moves up to about 36% of the frame, above the speaker's head,
  so the words and the floating graphics share the open air and nothing ever sits on the face.
- **Floating cutouts:** 3D clay-style characters and objects (an eraser with scissors, a green
  triangle, a cube, a ball) float above her head with no card, no frame, a soft shadow and a slow
  bob. Illustrated image cards (square, no radius) do the same for scenes.
- **Cream paper takeovers:** a full-frame or top-half cream sheet with a dotted grid and heavy deep
  maroon type. Words land one at a time at different sizes ("because we're gonna be using"), a small
  logo chip arrives last. A book-cover parody ("AI Agents for Dummies") uses the same sheet.
- **Small white notice card** ("Your subscription has been cancelled.") under an image card.
- **Giant word over the footage** ("GROK") with the caption word under it for the CTA.
- **Grade:** dim room, warm practical lights, strong colour on the speaker (red cardigan on a dark
  set), warm pastel palette on every graphic. The warmth and the pastels are the "cute".

Adopted (all from the EDL, see `scripts-and-editing.md`):
- `hook_variant: clean` with `hook_kicker` and `hook_sub` lines.
- `caption_style: word` and `caption_position: high` (captions stay low while the hook card is up,
  then move above the head).
- `pip: {style: cutout, float: true}` for transparent PNGs; `pip: {radius: 0}` for square image cards.
  `tools/cutout.py` makes a transparent PNG from any photo or render (rembg, free, local).
- Plate `words` (one word at a time at its own size, on `paper`, `dark` or `none`, optional `chip`),
  plate `toast` (white notice card with a title and dot), `takeover` with `bg: paper` or `bg: none`,
  `backdrop: {style: paper}` for a cream top half in `layout: split`.
- `look: {temperature: 5200, vignette: 0.35}` for the warm dim-room grade.

Where the characters come from: the engine floats any transparent PNG. Bruce supplies them once
(an illustrator, a licensed 3D or AI render with a commercial licence, or a photo of a real thing
cut out with `tools/cutout.py`: the truck, the phone, a review card, a tool). For AuburnSEO the
honest version of "cute" is real objects from the trade (a drill, a hard hat, a work van, a phone
showing a review) floating as cutouts, not a mascot pretending to be a product.

Not adopted: voice-only sound (keep the low music bed), the clipped peak, 4-6 s cards (ours are
2-3 s in a 30-45 s ad), text-only captions moving around the frame per word.

## Reference 5 (2026-11-17): "I bought every AI video editor", 80 s, 9:16, course-creator ad

Measured with `tools/reference.py` and transcribed: 80 s, 13 hard cuts (median shot 5.2 s), but 1.47
visual changes per second (4.0 per second in the hook), -14.1 LUFS, true peak -1.0, a music bed.
The script is a three-reasons structure: hook with a claim ("I bought every AI video editor so you
don't have to"), three problems, "so I built the other 90%", proof of work (10 years, 100 templates,
dozens of layouts, thousands of rules), the mechanism as a 10-step assembly line, CTA.

What it does on screen:
- **Speaker in a rounded, inset panel** with a neon-blue edge glow, over a dark navy grid stage. The
  panel is the bottom 40-45% of the frame with a small margin all round. Full-frame cutaways from a
  second angle and a second room break it up every 10-15 s.
- **Captions** one to two words, white, heavy, soft shadow, sitting in the seam between the stage and
  the panel (about 44-50% of the frame). Full-frame shots put them at about 65%.
- **Stage graphics, one per idea, 2-4 s:** a fan of cards arched over the head with view-count badges;
  an editing timeline with the right 90% dimmed and a big "10%"; phone mockups with a reel playing
  inside; a document icon; a comment card; a red "TIME SPENT FIXING" running clock with a small "fix
  this cut" note; a grid of project files with years; a swarm of small cards flung outward
  ("thousands of rules"); a browser window; a numbered 10-step checklist that completes itself row
  by row with progress pills and an expanding sub-panel (storyboard strip, waveform); a row of five
  small step icons with check badges.
- **Sound:** pops and clicks on graphics, a bed under everything, voice clean.

Adopted (all usable from the EDL, see `scripts-and-editing.md`):
- `split: {style: panel}` (or `edit.split_style: panel` in config): the speaker band becomes a rounded,
  inset panel with a brand-colour glow. `margin`, `radius` and `glow` are tunable.
- `caption_position: mid` puts the captions in the seam.
- Plates: `fan` (images or text cards in an arc, `badge` per card, `scatter: true` for the swarm),
  `steps` (numbered checklist that completes itself, optional thumbnail per row), `timer` (running
  clock with a red label and a note pill), `quote` (a real comment or review as a plain card),
  `files` (document icons with a badge letter, label, year), `tracks` (timeline rows with a bright
  window and a share label), `chips` items take `check: true`.
- Video insets take `pip.device: phone` or `browser` (a frame drawn around the video); still insets
  take `device: browser` with a `title`.
- **16:9 long form** (`ratio: "16:9"`, 1920x1080 or 2560x1440) for YouTube, VSLs and course videos:
  same EDL, same plates, safe zone for player controls, the 60 s ad rule switched off.
- **The assembly line as one command:** `tools/pipeline.py <edl>` runs inventory, transcription,
  storyboard, render, captions from the source, other ratios, QA, copy lint and the review page
  in order with a ticked checklist. That is the "10 step" idea, made of the tools that already exist.

Not adopted: the form-window mockup that imitates a lead form (never imitate Meta UI), the sponsored
tag, 4-6 s cards (ours are 2-3 s in a 30-45 s ad), text that moves around the frame per word.

## Training library, 20 videos (2026-11-23)

Bruce had a Chrome session collect 20 post-Andromeda YouTube transcripts (`docs/training/`, kept local). Each was read in full and checked against the engine; the collector's own summary overstated several points (J and L cuts are in one video, not three; "-23 dB" and "B-roll every 1.8-3.6 s" are one creator's settings; Charley T's "five ads" are five flexible ads, 15 creatives). Rules adopted are credited by video number in the reference docs.

| # | Title | Channel | Published | URL |
|---|---|---|---|---|
| 1 | The Easiest Way To Make Winning Meta Ads (in 2026) | Dara Denney | Aug 26, 2026 | https://www.youtube.com/watch?v=p4yXXdnCgWg |
| 2 | I Made 10,000 Ads, Here's What Works Right Now | Dara Denney | Sep 28, 2026 | https://www.youtube.com/watch?v=4wM-i1cxtAM |
| 3 | Learn 97% of Meta Ads in Under 19 Minutes | Sabri Suby | Jun 12, 2026 | https://www.youtube.com/watch?v=NTmWqnPIb2s |
| 4 | How I Make AI Static Ads (in minutes) | Dara Denney | Jun 25, 2026 | https://www.youtube.com/watch?v=5C5VhqW9HCc |
| 5 | The Only Static Ads Tutorial You'll Ever Need (29 concepts) | Alessio Cordeddu | May 24, 2026 | https://www.youtube.com/watch?v=tNe7Y9YU1y8 |
| 6 | How To Sound Design ANY Video In 15 Minutes | Gavin Herman | Jun 22, 2026 | https://www.youtube.com/watch?v=9jBic4IDfxA |
| 7 | 9 Meta Ad Hooks That Are Printing $$$ Right Now | Dara Denney | Jun 12, 2026 | https://www.youtube.com/watch?v=I8tXqqfjIX4 |
| 8 | If You Only Watch One Ad Creative Guide, Make It This | Alessio Cordeddu | Apr 19, 2026 | https://www.youtube.com/watch?v=6E7AzoOxHxQ |
| 9 | I Ranked 51 Meta Ad Creative Types (Tier List) | Dara Denney | Aug 13, 2026 | https://www.youtube.com/watch?v=KmbEjy0UBT8 |
| 10 | I Made 10,000+ Ads. Only 6 Hooks Kept Winning | Fraser Cottrell | Sep 26, 2026 | https://www.youtube.com/watch?v=Mqj05tYuDI0 |
| 11 | The ULTIMATE Guide to Static Ads in 2026 | Alex Cooper | Jul 30, 2026 | https://www.youtube.com/watch?v=XQwJRuN8p-Q |
| 12 | I paid Alex Hormozi $235,000 for his Facebook Ads Strategy | Ben Heath | Sep 23, 2026 | https://www.youtube.com/watch?v=oTWfDI_91Fs |
| 13 | $300m of Meta Ads Hacks in Under 22 mins | Sabri Suby | Sep 11, 2026 | https://www.youtube.com/watch?v=QN_LVgvik-k |
| 14 | Copy This Simple Meta Ads Strategy | Professor Charley T | Aug 10, 2026 | https://www.youtube.com/watch?v=4DutxlMzqgc |
| 15 | How to Scale Facebook Ads on a Low Budget (Post-Andromeda) | Sergio C | Aug 23, 2026 | https://www.youtube.com/watch?v=rBD9xJswb5k |
| 16 | How to Edit Videos With Claude Code (From a 10-Year Editor) | Stockton Walbeck | Oct 28, 2026 | https://www.youtube.com/watch?v=gM40EV6Esh0 |
| 17 | How to Edit Video Ads With AI (Step by Step with Claude Code) | Mr. Paid Social | Nov 11, 2026 | https://www.youtube.com/watch?v=Y5U33fM4nAg |
| 18 | I Fully Automated My Video Editing Using Claude Code | Christian Peverelli | Oct 4, 2026 | https://www.youtube.com/watch?v=HzXD4GVqXwM |
| 19 | How I Fully Automated My Video Editing (Claude Code) | Jason Cooperson | Jun 29, 2026 | https://www.youtube.com/watch?v=XeTAlZiIWHE |
| 20 | How I Get Claude To Edit My Videos (Step-By-Step) | Matt Wolfe | Nov 4, 2026 | https://www.youtube.com/watch?v=ep4psgAFOqc |

Adopted, by area:
- **Cutting and sound (V6, V16-V20):** cut edges snap to the waveform; equal-power crossfades at every seam; music set relative to the voice with an EQ dip in the voice band; music sections (suspense under the hook, then a low bed); lighter 2:1 voice compression with a 15 kHz low-pass; SFX peak on the visual peak and a busyness check; new SFX impact, suckback, hit.
- **Review loop (V17, V18, V20):** a fresh-eyes review by a separate subagent before Bruce sees a cut; a session log of what was tried; every note saved as a rule the same session; review notes that persist and click to seek.
- **Hooks and concepts (V1, V2, V7, V8, V10):** a hook template library mapped to funnel stage; self-selection scoring ("who will this attract?"); big swings, not word swaps; hello and close concepts; one non-PAS concept per batch; format templates (yapper, amateur investigation, David vs Goliath, green-screen commentary).
- **Statics (V4, V5, V11, V13):** hierarchy, one-second test, max 3 text elements, 11 templates including the raw `lofi` photo.
- **Copy (V11, V13, V20):** assume no one knows the brand; exact customer words; one long story variant; lead-in on the high point; no AI-isms.
- **Launch (V12-V15):** 7-day kill window with an account-wide check first; small-budget fair test with an impression cap; protect a working campaign and test new batches on the side; Instant Form disqualification and phone verification; budget steps only while beating target.

Rejected, and why:
- Volume plays sized for $1,000+/day accounts (50+ ads a week, 20-40 headlines, zombie campaigns, 30-50% of spend on partnership ads): Bruce's budget cannot feed them (Sergio C, V15: "You graduate into volume").
- Faked street interviews, AI investigation ads, AI people, phantom unbranded pages, press logos, price anchors, BOGO, sellout claims: compliance.
- Paid tools (Eddie, Tella, Epidemic Sound, ElevenLabs, a Gemini review layer by default) and downloading other people's videos as B-roll.
- Single-creator numbers as rules: Jason Cooperson's -23 dB music slider (V19), Matt Wolfe's 1.8-3.6 s B-roll cadence and magenta captions (V20), quoted hook rates of 45% and 77% (V2, V7).
- Automated J and L cuts: they move audio across a seam and can break lip sync; manual only, where B-roll covers the picture.

## Reference 7 (2026-12-03): "edited with Claude Code" walkthrough, four phone recordings, 9:16 short inside

Four phone recordings of one walkthrough (about 2 minutes). Transcribed; the finished 9:16 short shown in his review page
was cropped and studied frame by frame. Higgsfield (AI second camera angle) is set aside at Bruce's request.

What he says the editor does, and where it lives here:
- Drop in the raw take, cut mistakes, restarts and long pauses, listening to every word: `tools/transcribe.py`,
  `tools/selects.py`, pause tightening, `tools/fillers.py`. Already here.
- "Pick the takes to keep, then check every single cut so nothing sounds chopped up": selects plus the cut checks
  (edges snapped to the waveform, crossfades at every seam, QA "cut lands in speech", "no repeated words across cuts").
  Already here. His 67 s raw to 46 s is the same job.
- "A little review page so I could watch the exact cut": `tools/review.py` (notes kept, click-to-seek). Already here.
- "Pull in all the different real pages and logos I'm talking about": real pages with `tools/capture.py` (screenshot or
  scroll video); logos and icons are new here (below).
- Second camera angle from Higgsfield: not adopted (Bruce). One-camera alternative already here: alternating punch-in
  framings (`edit.auto_alternate_zoom`) and a full-frame cutaway between card sections.

What the finished short looks like, and what was built:
- **Light stacked layout**: light grey page, a white rounded card with a faint dotted grid on top for every graphic,
  the speaker in a rounded card below with a soft shadow, captions in the gap between. Built as `split: {style: stack}`.
  His proportions fill the whole frame (organic YouTube); ours are set for Reels ads: stage card 14.5% to 43%, captions
  from 44%, speaker card 54% to 94% so the face sits above the bottom 35% the app UI covers.
- **Two-voice captions**: the words in a heavy black sans that appear as spoken, the last word on its own line in a grey
  serif italic ("There's a free / Claude", "with over / 77,000 stars"). Built as caption style `duo` (Instrument Serif,
  OFL, in brand/fonts). Over the typing sections he switches to one word in a grey box ("just", "topic"): style
  `chip`, switched by section with `caption_sections`.
- **Stage cards** (each fills the stage card exactly, light or dark): app-icon tiles joined by "+", with a ring drawn
  around one (`icons`); a dark card with a header line, a star and a count-up number with sparkles, serif sub line
  (`counter`); "the last 30 days" over a grid of day tiles (`calendar`); columns of logo, count-up number, serif label
  and small sub (`platforms`); a generic input box typing a command with a suggestion menu (`typing`); option cards with
  serif labels, one selected (`choices`); a centre pill with logos around it joined by lines drawn one at a time (`network`).
- **Icons and logos**: 112 Lucide UI icons (ISC) and 40 Simple Icons brand logos (CC0, official colours) in
  tools/plates/icons, used by any card as `ui:calendar`, `brand:google`. Brand logos only name the platform being talked
  about, never imply endorsement (compliance rule 8).

Not adopted: Higgsfield and any AI-generated second angle or person; his exact full-frame proportions (they put text and
the face under the Reels UI); copying a real app's interface for the typing card (ours is generic).
