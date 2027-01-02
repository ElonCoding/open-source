# MediaTrace report

Date: 2027-01-02. Version 0.2.0 (adds CLIP match).

## The most important thing

**Check the claim, not only the pixels.** The common false post is a real photo with a wrong date or place. Edit detectors cannot see that. MediaTrace asks what the source claims, then tests it against camera time, GPS, sun height and earlier copies. Among the tools reviewed below, none was seen to do this in one place. The search was not exhaustive, so do not advertise it as "first".

## 1. GitHub presence

| Repo | Stars | Last push | What it does | Gap |
|---|---|---|---|---|
| [exiftool/exiftool](https://github.com/exiftool/exiftool) | 5,519 | 2026-12 | Metadata | Metadata only |
| [JohannesBuchner/imagehash](https://github.com/JohannesBuchner/imagehash) | 3,904 | 2026-12 | Picture hashes | A library, not a tool |
| [GuidoBartoli/sherloq](https://github.com/GuidoBartoli/sherloq) | 3,296 | 2026-07 | Desktop image forensics | No video, no claim check |
| [bellingcat/auto-archiver](https://github.com/bellingcat/auto-archiver) | 1,182 | 2026-12 | Archives posts | Does not analyse |
| [Ghirensics/ghiro](https://github.com/Ghirensics/ghiro) | 529 | 2016-09 | Automated image forensics | Abandoned |
| [contentauth/c2pa-python](https://github.com/contentauth/c2pa-python) | 114 | 2026-12 | Reads Content Credentials | A library (used here) |
| [OM1QA/mediatrace-ai](https://github.com/OM1QA/mediatrace-ai) | 0 | 2026-12 | Media forensics, same name | See below |

Gaps come from READMEs and descriptions, not from running each tool.

**Name problem.** PyPI has no `mediatrace` package, but several GitHub repos use the name. `OM1QA/mediatrace-ai` is close to this project. Its README describes CLIP and DINOv2 copy matching and audio matching. MediaTrace now has CLIP, but not DINOv2 or audio. The two were not compared on the same pictures. It does not mention claim checks, sun checks or Content Credentials. Pick another public name before you publish.

## 2. Features

| Feature | State |
|---|---|
| Claim check: date, place, light, earlier copies | Built |
| A repost without metadata inherits the camera time of the first copy | Built |
| Sun and shadow time finder | Built |
| Offline Content Credentials validation, AI labels | Built |
| JPEG ghost, copy-move, hidden thumbnail, hidden data | Built |
| Video keyframes matched against photos | Built |
| Hash-chained custody log, HTML and JSON reports | Built |
| CLIP match for hard crops, filters and screenshots | Built. One 89 MB download, then offline |
| Audio matching | Next |
| Web archive lookup for first-seen date | Next. Needs network, so it must be opt-in |
| HEIC and AVIF input | Next. iPhones use HEIC |
| Reports signed with a private key | Next |
| One "fake %" score | Rejected. It hides weak evidence |
| Face recognition | Rejected. Privacy harm |

## 3. Measured results

**Correction.** The first version of this report said the edit tests used "27 real photos". That was wrong. Most were Windows artwork, and several were recoloured versions of one picture. The numbers below replace them.

The test set is now 18 different pictures: landscapes, buildings, a portrait, objects, and hard textures such as brick, grass and stars. The edits were made by script. The set is small, and the CLIP limits were chosen on the same pictures, so expect lower scores in real use.

### Finding edited copies (18 pictures for each edit)

| Edit | Before | With CLIP |
|---|---|---|
| Crop to 60% | 16 | 16 |
| Crop to 35% | 9 | 15 |
| Grey, strong contrast | 18 | 17 |
| Colour filter | 18 | 17 |
| Screenshot with caption | 9 | 17 |
| Turned 12 degrees | 16 | 17 |
| Tiny, JPEG quality 30 | 18 | 17 |
| **Total** | **104 of 126** | **116 of 126** |

With CLIP, a crop pasted on a white page was confirmed for 13 of 18 pictures, and on a dark page for 15 of 18. The older method was not measured on those two.

The two columns are separate methods. MediaTrace runs both, so the older method still covers the few that CLIP misses.

| Safety check | Result |
|---|---|
| CLIP ranks the true source first | 143 of 144 |
| Wrong pictures confirmed, 18 different pictures | 0 |
| Different scenes under the same news banner confirmed | 0 of 459 |

**Why CLIP never decides alone.** CLIP compares meaning. On the artwork set, different pictures scored as high as 0.97, the same as true copies. So CLIP only suggests. MediaTrace then lays one picture over the other, and the points and the rest of the content must both agree. Without that, the item is shown "for context" only.

### Finding edits inside a picture

| Test | Found | False alarms on clean copies |
|---|---|---|
| JPEG ghost (pasted area with lower quality) | 17 of 18 | 2 of 36 |
| Copy-move (detailed area cloned) | 15 of 18 | 3 of 36 |

These score far better than before because the pictures have real detail. On smooth artwork, both tests missed most edits. A published benchmark found ELA weakest, with a 30.5% hit rate ([MDPI JSAN 15(3):40](https://www.mdpi.com/2224-2708/15/3/40)). MediaTrace shows ELA as a picture only and never raises a finding from it.

Automated tests: 109 pass, 90% line coverage.

## 4. Problems found in review, now fixed

Two reviewers attacked the first version, and a third attacked the CLIP code.

| Problem | Fix |
|---|---|
| A crafted picture could make the Content Credentials library contact an attacker's server | Identity lookups off, all hosts blocked. Confirmed with a traffic trap: the old settings leaked, the new ones did not |
| A blank UTC offset was read as UTC and gave false conflicts | Offset treated as unknown, with wide margins |
| A caption that mentions an AI tool was read as an AI label | Only the software fields count |
| Look-alike shots were called the same media | Second, local comparison. Look-alikes give a warning, not a conflict |
| A small JPEG could stall the program | Abnormal scan counts refused |
| Edits to claims, names and working pictures passed `verify` | Whole record and all pictures are hashed |
| Two different clips under one news banner were confirmed as the same | The whole overlap must agree, not only matching points |
| One damaged record could stop CLIP search | Damaged records are skipped and logged |
| Two uploads of one file at once could fail | Storage never overwrites, and matching runs one at a time |

## 5. Known limits

- Image decoding has size limits but no time limit or sandbox. Use a virtual machine for files you believe are hostile.
- CLIP searches the newest 20,000 pictures in the vault.
- The vault is not encrypted, and there is no delete button yet.
- Very large uploads pass through the system temp folder first.
- Files already in the vault before the last fix match as "look-alike" at most, unless the file is identical.
- The signer of Content Credentials is not checked against a trust list.
- The TinEye link could not be confirmed, because the site blocked the automated check.

## 6. Who did what

| Work | Model |
|---|---|
| GitHub numbers | Haiku |
| Feature research, correctness review, CLIP review | Sonnet |
| Security review, design and code | Opus |
