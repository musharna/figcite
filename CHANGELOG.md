# Changelog

Notable changes to figcite. Sections are dated by the commit that closed the
milestone. `v0.1.0` was tagged after the three milestones below had already
landed, so 0.2.0 is the first tag whose notes match its contents.

## Unreleased

### Fixed

- **A figure from a PDF is no longer credited, confirmed, to a paper the PDF
  only cites.** The first DOI printed on pages 1–2 was taken as the PDF's own.
  Of 54 real PDFs whose DOI is read that way, 7 (supplementary figures, a
  report, a review) gave another work's. A printed DOI now counts only if the
  PDF is headed with that paper's title, by CrossRef's record: all 7 are
  refused, and 43 of the 45 right ones kept. `figcite grab` stops and asks for
  `--doi`; a snip goes to `figcite pending`. A DOI in the PDF's metadata is
  trusted as before.
- **Two PDFs with one name are not guessed between.** A snip from `main.pdf`
  was credited to the first `main.pdf` on disk. All of them are read now, and
  if they are different papers the snip waits in `figcite pending`.
- **A search page is not the paper.** A window titled `<title> - Google Search`
  (or YouTube, or PowerPoint) was credited, confirmed, to the paper of that
  title in the Zotero library, and a Google Scholar search for a DOI to that
  DOI. The rest of the window title must now name the paper's own journal or
  publisher, or a site or reader that shows papers.
- **A look-alike picture in a PDF is marked unconfirmed.** PDF pictures are
  matched by how they look, and every match kept the stored record's
  "confirmed": a figure from an eLife paper was credited to a PNAS paper. Only
  a near-identical picture (at most 2 of 64 bits apart) filed under one source
  stays confirmed.
- **Retracted papers are labelled as retracted.** figcite read only the field
  CrossRef puts on the retraction notice, not the one on the retracted paper.
- **`figcite apply` on a cited deck no longer loses a slide.** If a slide came
  after the credits slide, the second run dropped one of the deck's own slides.
- **`figcite apply` keeps the alt text you wrote** and puts the source after it.
  It was overwritten, also on pictures with no source.
- **The alt text of an unconfirmed picture no longer names the guessed paper**,
  as its caption and credit already did not. `--allow-unconfirmed` still does.
- **No contact address is sent to CrossRef unless you set `FIGCITE_MAILTO`.**
  A developer's address was the default, so every installation sent it.
- **The licence link shown is the one the reuse verdict came from.** For a paper
  with several licences figcite judged all of them but always showed the first
  link, so "no derivatives" could sit beside a plain CC BY link.
- **`figcite whereis` names every paper that holds the figure, not just one.**
  A figure published twice (a reprint, a preprint and its article) matches both
  papers equally. `whereis` answered `match` with the one whose PMC ID sorts
  first and did not mention the other. It now answers `could-not-decide` and
  lists the DOIs.
- **The README said `figcite pending` lists the newest capture first; it lists
  the oldest first, and stays that way.** `confirm m0` names a capture by its
  place in the list, and the watcher adds captures while it is on screen. Newest
  first, a new capture would become `m0` and the DOI would go to it.
- **One long URL no longer fails a whole cited PDF.** `figcite apply` on a PDF
  measured a credit's run of characters with no spaces (a long URL, a title in
  Chinese) as if it took one line. Past some 600 characters it stopped with
  "text does not fit" and wrote nothing; a shorter one was drawn below 9pt. It
  is now measured as it is drawn, and one longer than a page continues on the
  next page.
- **`figcite grab` on a rect too small to hold a pixel says so.** A rect such
  as `10,10,10.001,10.001` printed MuPDF's "Invalid bandwriter header
  dimensions/setup"; the error now gives the crop's size in pixels and says to
  raise the dpi or crop a larger rect.
- **`figcite zotero status` with nothing configured names `figcite zotero
  configure`.** It advised setting environment variables, which the clipboard
  watcher does not see when they are exported from a shell.
- **A Zotero API key that cannot be sent is no longer printed.** A key with
  a trailing carriage return (`--api-key "$(cat key.txt)"` from a Windows
  file) was refused by `requests` with a message that quoted it, and figcite
  passed that message on to `figcite zotero configure`'s stderr, the
  watcher's line in `watch.log` and `pending.json`. The error now says the
  key cannot be sent as a header, without saying what it is.
- **Environment credentials work beside a broken Zotero config file.**
  Setting `FIGCITE_ZOTERO_API_KEY`, `FIGCITE_ZOTERO_LIBRARY_ID` and
  `FIGCITE_ZOTERO_LIBRARY_TYPE` for one run still failed with "could not
  read zotero.json" when that file was cut short; when the environment
  names all three, the file is no longer read.
- **Zotero items dated before 1900 keep their year.** An item dated 1859
  had no year in its short cite or candidate, and a Zotero attachment
  named "Darwin - 1859 - On the Origin of Species.pdf" was searched with
  its author and year; years from 1000 on are now read.
- **A long run of spaces in a browser tab title no longer stalls Zotero
  matching.** Splitting the site name off a tab title took time quadratic
  in a run of blanks with no separator after it.
- **An empty `FIGCITE_HOME`, `FIGCITE_LIBRARY`, `FIGCITE_ZOTERO_CACHE` or
  `FIGCITE_ZOTERO_CONFIG` means the default, not the current directory.** A
  variable exported but empty was read as `Path("")`, which is `.`: with
  `FIGCITE_HOME=""` the manifest, staging folder and library were written into
  whatever folder the shell stood in, and with `FIGCITE_ZOTERO_CONFIG=""` the
  current directory was read as the credential file, so complete credentials
  from the environment were refused with `Is a directory: '.'`. Empty is now
  unset, as it already was for the Zotero credential variables.
- **A `FIGCITE_ZOTERO_TTL_HOURS` that is not a number is reported by name.**
  `figcite zotero status` failed with `could not convert string to float`, and
  nothing said which setting held the value. figcite now prints
  `FIGCITE_ZOTERO_TTL_HOURS='…' is not a number of hours; using 168.0` on
  stderr and carries on with the default; an empty value is the default.
- **`figcite corpus build --limit N` reports every DOI.** On reaching the
  limit the build stopped, so the DOIs after that point got no outcome and
  the printed tally no longer added up to the DOI count it announced. Every
  DOI is reported now: an open-access paper the limit kept from being fetched
  is `past-limit`, and the rest keep their own reasons (`not-open-access`,
  ...).
- **`figcite whereis` and the duplicate-figure report give the same answer
  however the corpus was built.** The figure index was read in the order it
  was built, so a figure filed under two papers at the same distance was
  named after whichever was indexed first, and the other papers carrying a
  figure (the deck audit's duplicate column) were listed in index order. The
  index is now read in paper and label order.
- **`figcite whereis` on an image that is not there says so.** A path to a
  missing file was reported as `error: "unrecognized ref 'fig.png'"`, as if
  the name were bad syntax; it now reads `error: no such file: fig.png`. The
  web UI's Where is tab still answers such a path with the same 400.
- **The top-level `error:` line prints the message, never a repr, and never
  nothing.** An error that reached figcite's last-resort handler as a
  KeyError printed its message in quotes, and one raised with no message at
  all (a `MemoryError` decoding a huge image) printed a bare `error: `. The
  quotes are gone, and an empty message is replaced by the error's type.
- **`figcite autostart install` and `start` work for a Windows user name
  with an apostrophe.** The Startup folder's path was pasted into a
  PowerShell single-quoted string without doubling its quotes, so for
  `C:\Users\O'Brien` the start command did not parse and the watcher never
  started. A typographic quote (`’`) did the same. Quotes are now doubled,
  as PowerShell reads them.
- **Re-running `figcite autostart install` no longer starts a second
  watcher beside an orphaned one.** `install` checked only for a running
  supervisor, so a watcher that had outlived its supervisor got a second
  one started next to it. `start` already refused that case. `install` now
  uses the same check.
- **`figcite bib --check` says when ghostcite cannot start.** A ghostcite on
  PATH whose interpreter is gone (a pipx shim after a Python upgrade) crashed
  the check with "No such file or directory" naming the ghostcite file that
  is there. It is now an error that names ghostcite, says it could not be
  started, and suggests `pipx reinstall ghostcite`; the .bib is still written.
- **Stopping `figcite ui` with Ctrl-C closes its listening socket.** Ctrl-C
  is the only way the UI stops, and nothing closed the server when it did, so
  the socket stayed open until the collector found it and
  `python -X dev -m figcite ui` ended with "ResourceWarning: unclosed
  <socket.socket ...>". The server is now closed on that exit.
- **`match.by_dhash` no longer reports a margin of 999.** A corpus
  row whose perceptual hash had a different width from the query's (a
  hand-edited `dhash`, or one from another hash size) counted as comparable,
  and `hamming`'s "cannot compare" sentinel was ranked as its distance. When
  it was the runner-up, the Match reported margin 999, wider than a 64-bit
  hash can be. Such rows are now left out of the comparison.
- **A damaged Firefox session store can no longer make figcite expand it
  far past its declared size.** The session-store decoder copied every
  repeat the file described in full and only then cut the result to the size
  the file's header declares, so a 64 KiB store whose header said 16 bytes
  took about 16 MiB of memory to read, and a larger one proportionally more.
  Decoding now stops at the declared size.
- **A corpus build indexes every figure of an article with more than 1,000
  files.** The S3 listing of an article's files answers 1,000 keys a page,
  and only the first page was read, so a figure listed after it was never
  indexed. Every page is read now.
- **An article with an S3 folder named like `PMC1.²/` is no longer reported
  failed.** The version test passed digits such as `²` that are not numbers,
  and reading one as a version number raised `ValueError`, so the build
  marked the article failed; such a folder is skipped now and the newest
  numbered version is used.
- **`figcite apply` on a PDF it already cited no longer stacks a second
  copy.** The README says `apply` is idempotent, and on a `.pptx` it is, but
  re-running it on a cited PDF drew every caption again over the first and
  appended a second credits page. The captions and credits pages `apply`
  adds to a PDF are now marked, and a re-run takes them off before drawing
  new ones. A PDF cited by an earlier figcite carries no mark, so the first
  re-run on it still stacks once.
- **A PDF caption on a rotated page sits under the image, reading across.**
  On a page with `/Rotate` (a landscape page exported as a turned portrait
  one), the caption was laid out as if the page were not turned, so it was
  drawn sideways along the image's side. It is now placed under the image
  as the page is shown, and turned with the page.
- **`figcite grab` answers a rect or dpi MuPDF cannot take with an error that
  names it** (issue #19). A finite `--rect` coordinate past the range of a C
  float (`0,0,1,1e300`, or `1e38` with `--frac`, which the page size scales)
  printed `error: in method 'fz_make_rect', argument 4 of type 'float'`, and a
  `--dpi` whose image MuPDF refuses to allocate (`--dpi 1000000` on a whole
  page) printed `error: code=5: Overly large image`. A crop whose edge, at
  that dpi, lands past pixel 16,777,216 (where MuPDF clamps pixel
  coordinates) rendered an image cut short at that pixel and reported
  success, or, lying wholly past it, failed with `Invalid bandwriter header
  dimensions/setup`. All of these are now refused before rendering, naming
  the rect, or the dpi and the pixels it would reach. The same refusal is what the nightly fuzz property expected, so the
  mutation run that aborted on it can check mutants again.
- **With PyMuPDF not installed, figcite says `No module named 'pymupdf'`**,
  not `No module named 'fitz'` (the alias it falls back to for PyMuPDF 1.23),
  which pointed at `pip install fitz`, an unrelated package.
- **A browser snip reads the Firefox history it copied when the temp
  directory's path holds a `#` or `?`.** The copy was opened through a
  SQLite address that took the path as written, so `.../hist#1/places.sqlite`
  opened `.../hist` instead, created it read-write, and reported the history
  as unreadable. The path is now quoted into the address.
- **Stripping a browser's name off a window title, and a publisher's view
  (`/full`, `.pdf`, `v2`) off a DOI in an address, take time linear in the
  text.** A title with a long run of spaces and no browser suffix, or an
  address with a long run of view-like segments that did not end the
  address, was re-scanned from every position in the run (seconds for a few
  thousand characters, with the capture waiting on it).
- **`figcite watch` survives a non-English Windows and a non-ASCII user
  name.** Windows PowerShell wrote the watcher's output in the console's OEM
  code page, which figcite read as UTF-8: one localized message (a French
  "Accès refusé.") raised UnicodeDecodeError and ended the watcher, and a
  user name such as "José" made every command that needs the Windows profile
  report that WSL interop was off. The watcher and the profile lookup now ask
  PowerShell for UTF-8.
- **A watcher that was killed is no longer logged as a clean run.** When the
  PowerShell watcher died of a signal (`Stop-Process -Force`, the OOM killer,
  `wsl --shutdown`) without a WATCH_FAILED line, `figcite watch` printed
  nothing about it and exited 0, so watch.log read like a watcher that had
  reached its deadline. It now says which signal killed the watcher and exits
  1. Ctrl-C is still a clean stop.
- **Stopping a watcher that would not exit no longer leaves a zombie.**
  `figcite watch` terminated a watcher that ignored the request to exit but
  never waited for it, so the process lingered unreaped with its exit status
  unread. It is now waited for, and killed if SIGTERM does not end it.
- **watch.log says what failed when a capture's inference or citation lookup
  raises.** The "(inference failed: ...)" and "(citation lookup failed, ...)"
  lines, and the note filed on the record, printed only the error's message,
  which is blank for an error such as MemoryError. They now name its type.
- **A capture from a Firefox private window is searched by its page title.**
  " — Mozilla Firefox Private Browsing" stayed on the title sent to CrossRef
  search, so the search was for the paper's title plus the browser's name.
- **A PNG's XMP packet is XML when a title or citation holds a control
  character.** Office pastes a soft line break as a vertical tab (U+000B),
  and `embed` wrote it into the XMP raw, so every XMP reader rejected the
  whole packet, DOI and licence included. Characters XML cannot hold now
  read as a space there, as they already did on a slide.
- **A record holding a lone surrogate is stored instead of raising.** An
  unpaired `\ud835` escape in JSON figcite reads (CrossRef, Zotero, the web
  UI) became text no UTF-8 write accepts, so saving that record to the
  manifest or a sidecar raised `UnicodeEncodeError`. It is now written as the
  same escape and reads back unchanged. A high and a low surrogate side by
  side as two characters, which no JSON reads back as two, is refused with
  `ValueError` instead of being stored as the one character they encode.
- **A record whose field was set to the wrong type is refused, not lost.**
  Code that assigned, say, `rec.year = "2020"` after making a record had it
  written to the manifest, a sidecar or a PNG, and then every read dropped it
  without a word. Writing such a record now raises `ValueError`, and `embed`
  raises before touching the image or its sidecar.
- **`figcite apply --manifest talk.cited` writes `talk.cited.csv` and
  `talk.cited.json`.** The flag is a path stem, but a stem with a dot lost
  its last part, so the manifest landed on `talk.csv` / `talk.json` and
  overwrote whatever the user kept under those names. Same for a PDF deck.
- **`figcite apply` no longer fails after writing the deck when the terminal
  cannot show ⚠.** On a Windows code-page stdout (output redirected) the
  unsourced-picture warning raised an encoding error, so the command exited 1
  with the rest of its report lost. A character the terminal cannot show is
  now printed as an escape instead, for every command.
- **`figcite register --this-work --adapted-from <DOI>` keeps the
  adaptation credit.** It was dropped without a word, so the "[figure adapted
  from ...]" line never reached the slides.
- **`figcite bib --help` says where the BibTeX goes for a `.json` manifest
  or the whole store:** stdout, not `<source>.bib` as the help claimed.
- **`figcite bib` on a malformed apply-manifest `.json` names the file.** It
  printed only "Expecting value: line 1 column 1 (char 0)" (or an
  AttributeError for JSON of the wrong shape).
- **`figcite zotero status` says why a config file was refused.** A key file
  of mode 644, or one that could not be read, was reported with the
  "set FIGCITE_ZOTERO_API_KEY ..." advice for an install that was never
  configured; it now prints the reason, e.g. "Fix with: chmod 600 ...".
- **`figcite ui`'s Deck tab renders a row whose licence verdict is a name
  like `__proto__` or `constructor`.** The verdict-to-label map inherited
  those names from JavaScript's Object, so such a verdict (from a
  hand-edited sidecar, say) made the whole deck table fail to render. It now
  shows as itself in warn styling, like any other unmapped verdict.
- **A tagged JPEG in a deck or PDF is credited as the confirmed record it
  is.** `figcite tag` files a JPEG's whole record under its sha256 but can
  fit only the citation into its EXIF, which reads back unconfirmed. The deck
  and PDF matchers read the EXIF first and stopped there, so a figure the
  user had confirmed was credited "SOURCE UNCONFIRMED". The manifest's sha256
  match is now tried first; embedded metadata still answers for a file the
  manifest does not hold.
- **`figcite audit` reads the manifest once per deck or PDF.** Every picture
  with no sha256 match re-read and re-parsed the whole manifest for its
  perceptual lookup, and a PDF re-encodes every image, so a 60-image PDF
  parsed the manifest 61 times. The perceptual lookup also searched the
  global store rather than the manifest the caller handed the matcher; it
  now searches that manifest.
- **A caption goes under a picture as it is drawn on the slide.** `apply`
  placed a caption from a picture's unrotated box, so a picture turned 90
  degrees got its caption across its middle, and a picture running off the
  foot of the slide got a caption below the slide, where it is never shown.
  A caption now goes under the picture's rotated outline and is kept on the
  slide.
- **Citations read CrossRef's title markup as text.** CrossRef serves titles
  with inline JATS/HTML markup, and the citation and the record's title kept
  it, so a slide credit read `Role of <i>E. coli</i> in H<sub>2</sub>O`. The
  tags are now dropped (`Role of E. coli in H2O`); a `<` that opens no tag,
  as in `p < 0.05`, is kept.
- **A CrossRef reply holding a lone surrogate escape is returned and cached.**
  A work whose JSON held an unpaired `\ud835` failed the lookup with a
  UnicodeEncodeError and left an empty cache file. The cache stays UTF-8
  text, with such a character written back as its `\u` escape.
- **An empty `FIGCITE_CACHE` or `FIGCITE_CROSSREF_MIN_INTERVAL` is unset.**
  `FIGCITE_CACHE=""` put the CrossRef cache in the current directory and the
  Zotero snapshot in `./zotero`; an empty interval stopped every command,
  `--help` included, with a traceback. Both now take their defaults.
- **A non-numeric `FIGCITE_CROSSREF_MIN_INTERVAL` is reported by name.** It
  stopped every command, `--help` included, with `could not convert string
  to float` and nothing naming the setting. figcite now says which variable
  holds the bad value and uses the default 1.05 s.
- **`figcite ui` shows the answer for the figure and deck in the box, not
  an earlier one.** Searching a second figure on the Where is tab before the
  first search had answered, or auditing a second deck before the first audit
  had, painted whichever answer arrived last. A crop's ORB search takes
  seconds where a whole figure answers at once, so searching a crop and then
  the figure could show "found in your corpus" with the crop's DOI under the
  figure's path, and the Deck tab could show one deck's counts and table above
  the path of another. Only the most recent search or audit is shown now; an
  earlier one's answer, or its error, is dropped when it arrives.
- **A second click in `figcite ui` while a confirm is running no longer
  reports a failure.** A confirm can take up to a minute while CrossRef
  answers, and the card's buttons stayed live meanwhile, so clicking Confirm
  or "This is my own work" again sent a second confirm, which was refused
  with "no pending item" and shown as an error although the first had filed
  the capture. Apply did the same, and with "overwrite" ticked it ran two
  writes to one output file. The card's buttons, and Apply, are now disabled
  until their request has answered, and a request that never reached the
  server is shown as an error instead of only in the browser's console.
- **A CrossRef candidate scored 0 shows its score in `figcite ui`.** The
  pending card left the score blank for a candidate CrossRef scored 0 (or
  sent no score for), where `figcite pending` prints `0.0`; it now shows 0.
- **One damaged capture no longer empties the pending list in `figcite ui`.**
  A capture the page could not draw (one whose file name is not valid
  UTF-8) replaced every card with "COULD NOT LOAD PENDING ITEMS", hiding the
  captures that were fine. That capture now gets a card of its
  own saying it could not be shown, with its number and the reason and a
  Skip button, and the rest of the list is drawn as usual.
- **An empty DOI or citation no longer files a capture uncited.**
  `figcite confirm` (and the web UI's Confirm) refuses a capture it has
  nothing to cite with, because filing it deletes the capture's list of
  candidate DOIs. An empty or blank `--doi ""` or `--cite ""`, a picked
  candidate whose DOI was empty, or an inferred DOI recorded as empty got
  past that check: the capture was filed with no citation and its
  candidates were lost. These are now refused with the same message, and
  a citation of only spaces no longer marks a filed capture as confirmed.
- **One malformed capture no longer empties the pending queue.** A filed
  record or staged capture holding a value of the wrong type where figcite
  expected a capture size, a list of candidate DOIs or an evidence string
  made `figcite pending`, `figcite confirm` and the web UI's queue fail for
  every capture. Such a value now reads as missing for that capture alone.
  A staged capture whose `grounded` flag is anything but JSON `true` (the
  string `"false"`, say) is treated as a guess, as it should be, instead of
  as evidence that `figcite confirm N` would accept without a DOI.
- **A stray file in the library no longer breaks figure previews.** A
  `.figcite.json` file in the library that held a JSON list, number or
  `null` made the web UI's preview, `figcite whereis` and `figcite
  duplicates` fail for every filed figure whose file name sorts after it.
  And a `.figcite.json` left behind after its image was deleted was taken
  as the figure's file: its preview failed with a server error instead of
  "this figure's file is gone", and another copy of the same figure in the
  library, or a registered figure's original file, was never found.
  A registered figure whose recorded original file name was not text
  (a list or a number) failed its preview the same way, and so did a
  `.figcite.json` nested tens of thousands of brackets deep.
- **`figcite ui` no longer holds files open after answering.** Each preview
  of an animated GIF or multi-page TIFF left that file open, and each
  "Where is this from?" lookup left the corpus index open, until Python's
  garbage collector happened to close them. Both are now closed when the
  request is answered.
- **A figure with a transparent background previews on white.** The web
  UI's previews dropped transparency and kept the colour underneath, which
  is usually black, so a black plot saved with a transparent background
  (matplotlib's `transparent=True`) showed as a solid black square.
- **Dismissed captures are listed oldest first.** `figcite pending` listed
  captures dismissed as not attributable (`d0`, `d1`, ...) in an order set
  by their content hash, so the one just dismissed could be anywhere in the
  list. They are now in capture order, newest last, as documented. The
  `dN` numbers of existing dismissals change once; run `figcite pending`
  before `figcite dismiss --undo dN`.
- **`apply` and `confirm` recognise one file under two names.**
  `figcite apply talk.pptx -o TALK.pptx --force` on a Windows drive under
  WSL (where file names ignore case), or with `-o` naming a hard link to
  the input, rewrote the input, which `apply` promises never to do; it is
  now refused. And `figcite confirm N -o clip-....png`, given a relative
  name for the capture's own file, deleted the image it had just filed.
- **A browser tab whose title holds a spaced dash no longer grounds on a
  different paper.** For "Deep learning – a primer - Nature Methods" the
  Zotero lookup cut at the first dash, so the paper's own title was never
  tried and "Deep learning", a different paper's exact title, was. The site
  name is now cut at the last separator.
- **An entry in Zotero's DOI field that is not a DOI is no longer cited as
  one.** "n/a", "PMID: 123" or "doi.org/10.1038/x" became the item's DOI,
  and an exact title match grounded on it. Only a DOI is taken from the
  field now (the one inside "doi.org/..." or "DOI 10..."); a field with
  none falls back to the item's URL, as an empty one did. A snapshot synced
  before this keeps the old values until its next refresh
  (`figcite zotero sync` forces one).
- **A title in capitals matches the same title in your Zotero library.**
  "GRÖSSE DER DACHSE" did not match "Größe der Dachse", nor "KIRMIZI"
  "Kırmızı", because the comparison lowered case rather than folding it.
- **`figcite zotero sync` no longer fails on one odd title, and no longer
  damages the last good snapshot when it does fail.** A title holding a
  lone surrogate made every sync fail and left the snapshot empty; a sync
  that failed while writing (a full disk) left it cut short. The snapshot is
  now written whole or not at all.
- **A network that answers the Zotero API with its own page is reported as
  unreachable.** A proxy's HTML block page raised an error out of the
  Zotero lookup, and an empty JSON object was saved as an empty library,
  replacing the last good snapshot; both now read "Zotero unreachable" and
  keep the snapshot.
- **A hand-edited Zotero config of the wrong shape reads as "not
  configured".** A config holding a list, or a number where the library
  type belongs, raised an AttributeError from `figcite zotero status` and
  the clipboard lookup; it now names the field. A numeric `library_id` is
  still read. And `figcite zotero configure` writes the new key into a new
  private file and swaps it in, so the key is never in a world-readable file
  (over an existing loose config it was, until the write finished), and a
  save that fails partway (a full disk) leaves the working config in place
  rather than one that no longer parses.
- **A CrossRef reply asking figcite to wait "nan" seconds no longer fails
  the lookup.** A `Retry-After: nan` header on a rate-limited reply made
  every lookup behind it fail with "Invalid value NaN (not a number)". It
  is now read as a header that is not a number, and figcite waits the
  usual 2 seconds before asking again.
- **Lookups made at the same moment are spaced like any others.** Two
  confirms clicked together in `figcite ui` reached CrossRef in the same
  instant, past the one-a-second spacing that keeps CrossRef from refusing
  them; and a lookup that timed out did not count, so the next one went out
  at once. Every CrossRef request now waits its turn.
- **A DOI holding `#`, `?` or `%` is looked up, and linked, as itself.**
  Such a DOI (Wiley's older SICI DOIs can end in `#`) went into the CrossRef
  address as it was, so CrossRef was asked for a shorter, different DOI, and
  the record's doi.org link opened that one too. These characters are now
  escaped, for a DOI typed with `--doi` or read from a page's citation_doi
  tag. A SICI DOI ending in `#` is also read out of a PDF whole; before, the
  PDF reader stopped at the `#`. A `?` or `%` in a PDF's text is still read
  as the punctuation it nearly always is. A DOI with a `.` or `..` path
  segment, which no URL can ask for and none is registered with, is
  reported as not found instead of being looked up as another DOI or
  another CrossRef page.
- **The CrossRef cache no longer answers one DOI with another's work.** Its
  file names keep only letters, digits, `.`, `_` and `-`, and stop at 180
  characters, so `10.5555/a:b` and `10.5555/a;b` shared a file, and the
  second was given the first's title, authors and licence with nothing
  asked. A cached work is now used only for the DOI it names, and a cache
  file holding no work (an earlier version could write `null`, which then
  read as "no such DOI" for good) is asked for again.
- **A CrossRef reply that holds no work is reported as a failed lookup.** A
  proxy's HTML error page sent with status 200 made `figcite tag --doi`
  print a JSON parser's message, a reply with no work in it printed
  "error: 'message'", and a reply whose work was `null` was taken to mean
  the DOI does not exist, and remembered that way. Each now says "CrossRef's
  reply for <DOI> is not a work" with the reason, and nothing is cached, so
  trying again asks again.
- **A DOI prefix followed by punctuation is no longer read out of a PDF as
  its DOI.** Text such as "10.1234/." gave the DOI `10.1234/`, which names
  no paper, and since `figcite` takes the first DOI a PDF holds, it stood in
  front of the paper's real one. A `10.` followed by Arabic-Indic or
  full-width digits was taken for a DOI the same way. Neither is read as a
  DOI now.
- **An author CrossRef lists by a single given name is credited.** Such an
  author was left out of the citation, so a three-author paper was cited as
  "A & C", and a paper by that author alone was credited to its publisher.
- **A public-domain mark no longer outranks a stricter licence on the same
  paper.** A paper whose CrossRef record listed CC0 beside, say, CC BY-NC-ND
  was labelled "public-domain", though figcite gives a paper with several
  licences the verdict of the strictest. It is now labelled by the
  strictest (here "restricted-no-derivatives"). A paper whose only licence
  is CC0, or CC0 beside a publisher's own terms, is public domain as before.
- **A DOI pasted the way journals print it is understood.** "DOI:
  https://doi.org/10...." (or Springer's "DOI https://doi.org/...") lost its
  label but kept its link, so `figcite tag --doi` asked CrossRef for the
  link, and reported that the DOI does not exist. Every leading label and
  doi.org link (including `www.doi.org`) is now removed, as are full stops
  and brackets after the DOI however they are spaced.
- **`figcite autostart install` writes a launcher that starts the watcher,
  or says why it cannot.** With FIGCITE_HOME or HOME holding a space (a
  data dir under `/mnt/c/Users/Jane Doe`, say), the launcher sent the log
  to the wrong file and handed the watcher an argument it refuses, so it
  exited at once and was restarted, once a minute, without ever watching;
  such paths are now quoted. A path with a double quote or a line break,
  and an `--hours` of zero or less (or `nan`, `inf`), are refused before anything
  is written, since the launcher could never watch with them. When
  `wslpath` could not translate the Startup folder, the launcher was
  written into the current directory and the install reported success; it
  is now an error. An install whose log folder cannot be made no longer
  leaves a launcher behind, and `uninstall` still stops the watcher when
  the launcher was already gone.
- **A PDF figure also shown as a thumbnail on its page is no longer called
  decorative.** A PDF draws one stored image wherever a page places it, and
  figcite sized each image by its first placement only. A full-size figure
  whose thumbnail was drawn first counted as decorative, so `figcite audit`
  reported it as neither sourced nor "substantive but unsourced", `apply`
  left its page out of the no-source note, and a matched figure's caption
  went under the thumbnail. The largest placement now gives the size and
  takes the caption, and an image is decorative only if every placement of
  it is small.
- **A credit too long for one credits page continues on the next.** A
  credit taller than a whole page's room (a long author list typed in by
  hand, or an ordinary credit on a small page) was drawn from under the
  heading straight past the page's bottom edge, where nothing shows it. It
  is now cut between words and carried onto a new credits page. Credits
  that fit on a page are laid out exactly as before.
- **Captions and credits on a PDF keep every character of a citation.**
  They were drawn in a font that carries only Latin-1, and every other
  character came out as "?": the en dash of a page range ("1?9"), the Greek
  of "TGF-β", curly quotes, the em dash in figcite's own SOURCE UNCONFIRMED
  and RETRACTED lines, and whole author names in Cyrillic or Chinese. Such
  text is now drawn with a font that has the characters, embedded in the
  output PDF (once, however many pages use it). Text within Latin-1 is
  drawn exactly as before. A PDF whose credits need Chinese, Japanese or
  Korean characters grows by about 3.5 MB for the font.
- **`figcite apply` on a PDF credits a confirmed and an unconfirmed figure
  of one paper apart.** Credits were shared by DOI alone, so whichever
  figure came first wrote the credit for both: a confirmed figure's caption
  could cite the paper while its credit read SOURCE UNCONFIRMED, or a
  machine's unconfirmed guess was counted into a confirmed credit's
  "(2 figures)". They now get a credit each, so every caption agrees with
  the credit it points to.
- **`figcite audit` and `apply` on a PDF no longer leave it open when the
  record store cannot be read.** The PDF was opened before the store was
  read, outside the step that closes it, so a store read that failed left
  the document open (on Windows, locked against saving) until figcite
  exited. The store is now read first.
- **A browser snip no longer leaves a copy of your browsing history in the
  temporary directory.** To look up the page a snip came from, figcite
  copies Firefox's history (places.sqlite and its journal) and reads the
  copy; it never removed it, so every browser snip left another full copy
  of the history behind in `figcite-hist-*` folders. The copy is now
  removed as soon as it has been read, however the lookup ends, and a copy
  that fails part way is removed too. Copies left by earlier versions are
  not touched: delete the `figcite-hist-*` folders in the temporary
  directory to remove them.
- **A web page cannot stall a browser snip while its DOI tag is read.**
  Reading a page's `citation_doi` tag took time quadratic in the page's
  size on a page full of unclosed `<meta` openings: minutes for the 400 KB
  figcite reads. It is now linear.
- **More DOIs are read from the page a snip came from.** A DOI whose slash
  the address writes as `%2F` (Springer's article links, a DOI passed as a
  query value) is now read from the address, and a DOI holding `<`, `>` or
  `&` (Wiley's older SICI DOIs) is now read from the page's `citation_doi`
  tag as itself, not as `&lt;`/`&gt;`/`&amp;`, which CrossRef does not have.
- **A history entry with no visit on record no longer reports a visit in
  1970.** A page Firefox knows but has no visit for (a bookmark, an expired
  visit) was shown as visited at the Unix epoch; it now shows no time.
- **A malformed reply from NCBI or CrossRef is reported as a failed lookup,
  not a crash.** A PubMed, PMC or publisher-ID reply of an unexpected shape
  ended the whole browser lookup with "browser grounding failed" and an
  internal error, skipping the page's own `citation_doi`; it is now reported
  as LOOKUP FAILED for that route, and the remaining routes still run. A
  reply is read record by record, so a DOI it gave before a malformed record
  is still the answer. A Firefox profile removed while figcite lists the
  profiles no longer fails the lookup either.
- **One damaged JPEG no longer ends a deck or PDF audit.** A JPEG whose
  header carries an EXIF citation but whose image data is cut short read
  its citation, then crashed computing the picture's hash, and the crash
  ended `figcite audit` and `apply` for every picture. The damaged picture
  now gets the "no match (image could not be hashed)" row that the others
  already get, and the pictures around it are still matched.
- **A JPEG's EXIF citation written by other software reads as text.** When
  the ImageDescription tag was stored as raw bytes rather than ASCII, the
  recovered citation was the Python literal `b'M\xc3\xbcller 2020'`, and
  that is what the credits listed. It now reads `Müller 2020`. A tag
  holding a number is no longer taken for a citation.
- **A failed tag no longer empties the file it was writing.** Saving a
  record beside an image (`<image>.figcite.json`) emptied the old sidecar
  before the new one was ready, so a record that could not be written left
  the image with none. Writing the image itself had the same flaw: tagging
  a transparent figure to a `.jpg` name was refused only after the file at
  that name, the source itself when `-o` named it, had been emptied. Both
  are now written to a temporary file and moved into place, so a failure
  leaves the old file as it was.
- **Tagging to a `.png` or `.jpg` name converts what that format needs.**
  `figcite tag fig.gif -o fig.jpg`, or a CMYK JPEG (common for print
  figures) tagged to a `.png` name, crashed with "cannot write mode P as
  JPEG". The image is now converted when the conversion keeps what it
  shows: palette to RGB, CMYK to RGB, 32-bit integer values that fit in 16
  bits to 16-bit PNG. Two conversions are refused with the reason instead,
  because they change the figure: dropping transparency into a JPEG, and
  clipping a 16-bit or floating-point image to 8 bits.
- **figcite imports on a Python with no time zone database.** Every
  command failed at startup with `ZoneInfoNotFoundError` on Windows Python,
  which has no time zone data unless the `tzdata` package is installed.
  Without that data, capture times are now written in the machine's own
  time zone, with its UTC offset.
- **A sidecar saved by a Windows editor is read.** A `.figcite.json`
  edited in older Notepad, or written with PowerShell 5's `-Encoding UTF8`,
  begins with a byte order mark, and figcite treated it as having no record.
  It is now read like any other.
- **A Zotero-style PDF name with whitespace before `.pdf` still yields its
  title.** The file-name pattern ended in `$`, which skips exactly one
  trailing newline, so `Harris - 2020 - Title\n.pdf` was cut to `Title` but
  `Harris - 2020 - Title\n\n.pdf` was searched whole. The stem is now
  stripped after the extension is removed and the pattern ends in `\Z`. The
  tab-title tail pattern also ends in `\Z`; its input is always stripped, so
  its results do not change.
- **Filing a figure never replaces one already in the library.** A library
  file is named by DOI or citation and the capture time to the second, so
  two figures from one paper filed within the same second (a `figcite tag`
  loop, two quick Confirms in `figcite ui`), or an hour apart across a
  daylight-saving fall-back, got the same name, and the second was written
  over the first while the manifest kept both records. A name already taken
  now gets `-2`, `-3`, ... before the extension; a lone filing keeps the name
  it always had. And a `tag`, `grab` or `confirm` that failed after writing
  the image (the manifest could not be written) no longer leaves that image
  and its sidecar in the library with no record behind them. `-o` still
  writes exactly where it is told.
- **A figure filed after an unfinished manifest line is no longer lost.**
  The manifest holds one record per line. When its last line had no
  newline (a write cut short by a crash, a full disk or a killed process,
  or a hand edit saved by an editor that drops the final newline), the next
  figure filed was written onto the end of that line, where neither could
  be read back: the figure was reported filed and then never found by
  `figcite audit`, `apply` or the UI, and the record before it went with
  it. figcite now ends such a line before it adds the next record, so at
  most the unfinished half of a record is lost.
- **`figcite bib` keeps every entry when 27 or more works share a cite
  key.** Keys are first author plus year, with a, b, c ... added to tell
  works apart, and the 27th suffix after `z` was `{`. BibTeX counts that
  brace, so the entry ran on into the next one and the file lost an entry
  while looking whole. It bit most often on works CrossRef lists with no
  author and no year (all `anonnd`). Suffixes now go on `aa`, `ab`, ...; the
  first 26 are unchanged.
- **One record's stray brace no longer costs `figcite bib` another entry.**
  BibTeX finds where an entry ends by counting braces, and counts `\{` too,
  so a title, journal or author with a `{` or `}` that has no partner (or a
  DOI or url with one, which were written as they are) ended its entry on
  the next one, or ran it to the end of the file: ghostcite then checked a
  merged entry carrying one work's key with another's DOI. A lone brace is
  now written as `\textbraceleft{}` / `\textbraceright{}` in text and as
  `%7B` / `%7D` in a DOI or url; braces that pair are written as before.
- **A group author whose name holds the word "and" stays one author in
  `figcite bib`.** BibTeX splits an author list at every free-standing
  `and`, so a name CrossRef gives as one group author, such as Tabula Muris's
  "Logistical coordination and management", became two authors, and when it
  was the first author ghostcite compared the wrong surname. That word is now
  braced (`{and}`); no other name is changed.
- **A work several figures came from carries a retraction any of them
  recorded.** `figcite bib` writes one entry per work, and wrote it from
  whichever figure came first, so if that figure was captured before
  CrossRef flagged the work and a later one after, the RETRACTED note was
  left out, or not, depending on the order of the slides. Likewise, with
  `--include-unconfirmed`, a work one figure had been confirmed for was
  labelled "UNCONFIRMED figure-to-DOI link" when an unconfirmed figure of it
  came first. Both are now decided by all of the work's figures.
- **One odd tab in Firefox's session store no longer hides every open tab.**
  The open-tab reader trusted the shape of each window, tab and entry, so a
  single tab that was not an object, had an `index` that was not a number,
  or held a `url` that was not text (or one Python's URL parser refuses,
  such as an unbalanced `[` in the host) made the whole read fail: "Where
  is" showed no open tabs at all, and a snip taken with a screenshot tool
  reported the session store as unreadable. That tab is now skipped and the
  rest are offered. A paper open in two tabs whose addresses spell its DOI
  in different case is offered once, as one paper. And a session store cut
  off inside its header or a compressed sequence is refused with a
  ValueError naming where it ends, as every other corrupt store already
  was, instead of a raw IndexError or struct.error.
- **`figcite grab --image-index` on a rotated page crops the image.** On a
  page set sideways (`/Rotate` 90, 180 or 270, as a landscape figure or
  table in a portrait paper often is), the crop rendered whatever lay at the
  image's unrotated coordinates, usually blank page, and filed it under the
  paper's DOI as the figure. The image's position is now turned with the
  page, and the `rect_points` recorded with the crop are the ones `--rect`
  would need to reproduce it.
- **`figcite grab --image-index` names an image that lies off the page.**
  Cropping an image drawn wholly outside the visible page (some producers
  leave them there, and `figcite images` lists them) failed with MuPDF's
  "Invalid bandwriter header dimensions/setup". It now says "image N at
  [...] lies outside page P", as an off-page `--rect` already did. An image
  that only overhangs the page still crops to the part on it.
- **A DOI in a PDF's `/doi` Info entry is found.** `figcite grab` and a
  snip from a PDF reader looked for a `doi` metadata field first, but
  PyMuPDF shows only the standard Info fields, so a `/doi` entry (Elsevier
  writes one) was never read: such a paper's DOI came from the XMP packet or
  page text, or, when the first page cites another paper's DOI, was that
  paper's. It is now read, and reported as found in "pdf metadata field
  'doi'".
- **`fig.savefig("panel_a")` is filed under the name matplotlib wrote.**
  matplotlib saves a name with no suffix in its default format and appends
  it (`panel_a.png`), and an explicit `format=` wins over the suffix.
  `figcite.mplhook` judged by the suffix of the name it was given, so with
  `install()` active `fig.savefig("panel_a")` and
  `fig.savefig("raw", format="png")` wrote a PNG that was never filed, with
  no warning; `fig.savefig("a.png", format="pdf")` wrote a correct PDF and
  then raised RegistrationError; and `mplhook.savefig(fig, "out")` wrote
  `out.png` and then failed with FileNotFoundError. Each now files (or, for
  a vector format, passes through) the file matplotlib actually wrote.
- **`figcite.mplhook.install()` is safe to call from several threads.** Two
  installs racing could store the patch as "the original" savefig, after
  which every `fig.savefig` recursed until RecursionError; and a save
  running while another thread called `uninstall()` raised and wrote
  nothing. Both now save normally. The `savefig()` helper also closes the
  figure it hashes instead of leaving the handle open until garbage
  collection.
- **`figcite ui --port 80` serves its own page.** A browser leaves the
  default port out of the address it sends, and figcite took a request for
  `127.0.0.1` with no port for a forged one: the page and every button
  answered 403 "unrecognized Host". On port 80 the name without a port is
  now accepted, from the browser's address bar and from the page's own
  requests; on every other port it is refused as before.
- **`figcite ui` checks the type of every field a request sends.** A flag
  sent as text was read by whether it was empty: `"force": "false"` to the
  apply route overwrote an existing output file, and `"own_work": "false"`
  to the confirm route filed someone else's figure as your own work.
  `"pick": true` filed the second candidate. A flag must now be `true` or
  `false`, `pick` a whole number and every other field a string (or `null`
  where a field is optional); anything else is refused, naming the field.
  The web page always sent the right types, so it works as before.
- **One malformed pending file no longer breaks `figcite pending` and the
  UI.** A staged `.pending.json` holding valid JSON of the wrong shape (a
  list, `null`, a record without its `png`) made `figcite pending` and every
  card in `figcite ui` fail, for every capture. It is now read as the
  unreadable file it is, and its capture is listed as unenriched beside the
  others.
- **One odd sidecar in the library no longer stops the clipboard watcher.**
  Copying an already-filed figure again makes `figcite watch` search the
  library's sidecars for it. A sidecar whose `clipboard_capture` was null or
  not an object, or a figure deleted while the search ran, raised out of the
  watcher and ended it, so nothing copied afterwards was filed. Such a
  sidecar is now passed over and the search goes on.
- **A browser tab title with a long run of blanks no longer stalls the
  watcher.** Trimming the browser's name off a tab title took time growing
  with the square of the longest run of spaces in it: about 4 s for 20,000
  no-break spaces, on every snip taken from that tab. It is now linear and
  gives the same result.
- **A PDF whose file name holds square brackets is found on disk.** When a
  snip's window title named a PDF such as "Smith [2019] review.pdf", the
  search for that file read the brackets as a pattern, so the file was never
  found, its DOI was never read, and the capture was filed as "no such file
  was found on disk". A name holding a Unicode line or paragraph separator
  was missed the same way. Both are now found.
- **`figcite confirm` and `dismiss` act only on a label `figcite pending`
  printed.** A label was read as any integer and used as a list index, so
  `figcite dismiss -1` (or `m-1`, or `confirm -1`) acted on the last capture
  in the queue and reported success, and `+1`, ` 1` or `1_0` named a capture
  under a label no listing shows. Those are now refused as "no pending item",
  exit 2, as a number past the end of the queue already was. `m01` still
  names `m1`.
- **`figcite confirm --pick -1` no longer files the last candidate.** The
  candidate number went to the service unchecked and indexed its list from
  the end, so a negative pick filed a confirmed citation to a candidate the
  user had not chosen. It is now refused as "no candidate -1 on ...", exit 2.
- **`figcite grab --rect` with a part that is not a number says what it
  wants.** `--rect 1,2,3,x` exited 1 with Python's "could not convert string
  to float", where `--rect 1,2,3` exits 2 with "--rect wants x0,y0,x1,y1".
  Both now get the second answer.
- **`figcite audit deck.pptx` no longer labels a picture `None`.** A
  picture whose record has no short citation and no DOI (a clipboard capture
  filed with its context only) printed `UNC None`. The row now names the
  capture's context, or "(context only)", as the PDF route already did.
- **`figcite corpus build` asks about each paper once.** A DOI held by
  several Zotero items (one paper saved twice, or its DOI written in another
  case) was handed to the build once per item, so the paper's figures were
  downloaded again for each, it was counted again in the tally and against
  `--limit`, and "N DOI(s) in your library" counted items.
- **A caption for a figure inside a moved or resized group sits under the
  figure.** A picture in a PowerPoint group stores its position in the
  group's own coordinates, and moving or resizing the group changes only
  the group's. `apply` read the picture's own numbers as slide positions,
  so its caption went where the figure had been before the group was moved,
  at the figure's unscaled width; and `audit` reported the unscaled size,
  so a figure shrunk below `--min-inches` inside a group was still counted
  as substantive (and a figure enlarged past it, as decorative). Both now
  use the position and size the figure is shown at.
- **Re-running `apply` replaces a caption you grouped with its figure.**
  `apply` removes the captions an earlier run wrote, so a re-run does not
  stack a second copy, but it looked for them only at the top of each
  slide. A caption grouped with its figure (select both, Ctrl+G) survived,
  and the figure carried two captions, the old one still saying whatever
  the record said last time.
- **A source you confirmed is credited whichever slide comes first.** When
  a deck showed two figures from one paper, one confirmed and one matched
  only perceptually (a recompressed copy is always reported unconfirmed),
  the credits entry was written from whichever came first. With the
  unconfirmed one first, the entry read "SOURCE UNCONFIRMED" while the
  confirmed figure's caption printed the citation under the same number.
  The entry now prints the citation once any figure of that source is
  confirmed; each figure's own caption still says what is known of it.
- **One DOI spelled in two letter cases is one credits entry.** DOIs are
  case-insensitive, and CrossRef returns some in upper case while a DOI
  typed into `figcite tag --doi` is often lower case, so two figures of one
  paper got two numbered entries on the credits slide. `figcite bib`
  already treated them as one work; `apply` now does too.
- **`figcite apply --manifest` creates the manifest's directory.** The
  cited deck's directory was created if missing, but the manifest's was
  not, so `--manifest build/credits/talk` on a fresh checkout failed with
  "No such file or directory" after the deck had already been written.
- **The credits slide of a very small deck is a valid file.** On a slide
  narrower than 1.2 in or shorter than 2.1 in, the credits slide's title
  and body were written with a negative width or height, which the
  PowerPoint file format does not allow. They are now never smaller than
  zero.
- **One picture with unwritable text no longer fails `apply`'s manifest.**
  A record read from a picture's embedded metadata can hold a character
  UTF-8 cannot encode (a lone surrogate, which is also how Python spells a
  file name that is not UTF-8). The cited deck was saved, then writing the
  manifest failed with a UnicodeEncodeError and left the `.json` cut off.
  Such a character is now written as a `\udcff`-style escape, which the
  JSON reads back as the same character.
- **The figure index is closed after each use.** `figcite corpus build`,
  `corpus status` and the duplicate check run by `audit` and `duplicates`
  opened the index and never closed it, which on Windows holds the file open
  for as long as the process runs (so it cannot be moved or deleted), and on
  Python 3.13 prints a `ResourceWarning`.
- **A rebuild served something that is not an image keeps the figure it
  had.** `figcite corpus build` wrote each download to disk before reading
  it, so an error page served in place of an image, or a download cut short,
  replaced a figure already indexed (whose row still described the old
  image, so `whereis` searched a file it could not read) and was left on
  disk for a new one. The bytes are now decoded first; the paper is reported
  `failed` as before, and nothing of the bad download is written.
- **`figcite corpus build` writes only inside its image folder.** The paper
  id from Europe PMC and the image file name from the article were joined
  onto the image folder as they came, so one holding `..` or `/` (or, on
  Windows, `\` or a drive's `:`) wrote the download elsewhere on disk. Such a
  paper is now reported `failed`, naming the value refused, and the build
  goes on to the next.
- **`figcite corpus build` indexes every unlabelled figure of a paper.** A
  figure with no label in the article's XML (a graphical abstract, a figure
  in a box) was stored under the label "", and so was every other one in the
  same paper, so only the last of them stayed in the index; two figures that
  shared a label lost one the same way. Such a figure is now stored under its
  image's file name, and the second of two sharing a label as
  "Figure 2 (file name)". An index built before this keeps one row labelled
  "" per such paper beside the new rows until it is rebuilt from empty.
- **A perceptual hash that is not hex no longer counts as comparable.** The
  guard that keeps featureless images out of `whereis`, `duplicates` and the
  manifest's perceptual fallback read a hash with Python's `int(x, 16)`, so a
  hand-edited `dhash` such as `-1`, `0x1` or one with a stray space passed it;
  it now accepts hex digits only, and judges "all bits set" by the hash's own
  width rather than a fixed 64 bits.

- **`figcite audit` and `apply` on a PDF count an image they cannot read.**
  An image PyMuPDF refused to extract (a colour space it does not know, a
  zero-width image) was left out entirely: the audit counted one picture
  fewer than the document shows, and the credits page named only the other
  pages as holding images with no recorded source, so a page with an
  uncredited figure read as covered. Such an image is now a row of its own,
  "unreadable image (...)" with MuPDF's reason, as a .pptx picture already
  was, and its page is named on the credits page.
- **A browser snip whose lookup failed says so, instead of naming a miss.**
  When CrossRef could not be reached while checking a DOI read from the
  page's address or its citation_doi tag, the pending card said "candidate
  DOIs found but none resolved in CrossRef", which reads as settled, and
  invites dismissing the capture as not attributable. It now says LOOKUP
  FAILED, names the DOI and the error, and asks for a retry, as the PubMed
  and publisher-ID routes already did. And a copy of Firefox's history that
  sqlite could not read was reported as "no history entry titled ...
  (private-browsing windows leave no history)"; it now names the file and
  sqlite's error.
- **`figcite ui` can no longer be framed by another website.** The page
  did not tell the browser it may not be embedded, so a site open in the
  same browser could load the UI inside a frame, where its one-click buttons
  (Confirm, This is mine, Skip, Apply) could be clicked by a user who
  believed they were clicking the other site. The page now carries
  `X-Frame-Options: DENY` and `Content-Security-Policy: frame-ancestors
  'none'`, and opening it directly works as before.
- **A figure whose title or citation holds a Unicode line separator stays
  filed.** The manifest is one record per line, and figcite read it back by
  splitting at every kind of line break Python knows, including U+2028,
  U+2029 and U+0085, which a record's text holds as themselves. Such a
  record was cut in two and dropped without a word: `figcite tag` reported
  it filed, and `audit` and `pending` no longer knew it. The manifest is now
  split only at the newline figcite writes. Records already in the manifest
  were never changed on disk, so they come back as soon as this is
  installed.
- **One damaged line in the manifest no longer hides every record.** figcite
  skips a manifest line it cannot read, but it decoded the whole file before
  splitting it into lines, so a single byte that is not UTF-8 (a write cut
  off by a crash, a line saved from an editor in a Windows code page) made
  every command that reads the store fail. That line is now skipped like any
  other unreadable line, and every other record is read.
- **`figcite tag` names the file it actually wrote for a WebP, GIF, TIFF or
  BMP figure.** Those formats are written as a PNG so they can carry the
  record, but `tag` reported the name it had asked for, so
  `tag figure.webp` printed `tagged -> …--<stamp>.webp` (or `-o mine.webp`
  printed `mine.webp`), a file that does not exist, beside the `.png` it
  wrote. The file written and its record are unchanged; only the path
  reported is now the real one. `grab` and `confirm` file PNGs and were
  not affected.
- **`figcite apply` on a PDF no longer fails over a citation with line
  breaks in it.** A reference copied out of a PDF's reference list, or
  pasted on Windows, keeps a break at every line, and `--cite` stores it as
  typed. The credits page sized each entry's box without counting those
  breaks while the page drew a new line at each one, so a short citation of
  four lines stopped the whole document with "text does not fit". Captions
  and credits are now drawn as one paragraph, with the breaks read as
  spaces. A citation without breaks is laid out as before.
- **`figcite apply` on a .pptx no longer fails over a control character in
  a citation.** PowerPoint and Word put a vertical tab in copied text for a
  soft line break, and text taken from a PDF can hold a form feed. XML cannot
  hold either, and a citation with one stopped the whole deck with "All
  strings must be XML compatible" while its alt text was written. Each such
  character is now written as a space in the alt text, caption and credits.
- **`figcite ui` answers a request it cannot serve instead of hanging up.**
  A capture the watcher was stopped while writing (an empty or cut-off PNG)
  made the thumbnail request close with no response, and so did the pending
  list when the staging folder could not be found. They are now answered
  with an error that names the reason, as the page's other requests already
  were.
- **A transparent WebP or TIFF figure stays transparent when tagged.**
  figcite converts those formats to PNG so they can carry the record, and
  converted them to RGB on the way, so a transparent background came out
  opaque black: a black box around the plot on a light slide. The PNG now
  keeps the alpha channel. An opaque figure is written as RGB, as before; a
  transparent GIF, which kept its transparency as a colour key, now keeps
  it as an alpha channel.
- **A JPEG keeps a citation's non-ASCII letters.** figcite writes a JPEG's
  citation into its EXIF description and copyright, and Pillow stored any
  letter outside ASCII as `?`, so `Müller`, `Gómez` and every en dash were
  written as `M?ller`, `G?mez` and `?`, and the citation recovered from a
  JPEG whose sidecar was lost read the same. The values are now stored as
  UTF-8, which is how other programs read them, and are read back as UTF-8.
  A description that is not valid UTF-8 (one written in a Windows code page
  by another program) reads as before. ASCII citations are stored byte for
  byte as before.
- **A citation built from CrossRef no longer prints a doubled full stop.**
  Each part of the citation was closed with "." whatever it already ended
  with, so a work with no authors or publisher was credited "Anon..", an
  author CrossRef records with initials read "Smith, J. R..", a title that
  is a question read "Do badgers dig?.", and an abbreviated journal read
  "Mammal Rev..". A part that already ends in ".", "?" or "!" now gets no
  second stop. Records already in the library keep the citation they were
  made with.
- **`figcite grab` and `watch` find a DOI that a PDF carries only in its XMP
  metadata.** The XMP step read the packet's object number instead of its
  text, failed, and silently moved on, so a paper whose publisher stamped its
  DOI there (`prism:doi`, `dc:identifier`) and did not print it on its first
  two pages got no DOI, while the message still said XMP had been searched.
  The packet is now read, before the page text as intended, so a PDF that
  has both may now be credited with the XMP DOI rather than the first DOI
  printed on page 1.
- **A DOI is read correctly from an address that ends in a slash after the
  publisher's view.** For `…/10.3389/fpls.2017.00491/full/` (and `/abstract/`,
  `.pdf/`, `v1.full/`) figcite kept the view as part of the DOI
  (`10.3389/fpls.2017.00491/full`), which CrossRef does not have, so a snip
  from that page, or an open tab at that address, was not grounded from its
  address. The view is now cut whether or not a slash follows it.
- **A Nature article's DOI is found from its address when a query or anchor
  follows the article id**, as in `…/articles/s41598-019-42976-3#Fig1` (a
  figure on the page) or Nature's own `?error=cookies_not_supported`
  redirect. figcite matched the article id only at the very end of the
  address, so those addresses gave no DOI.
- **`figcite bib --check` no longer reports a bibliography clean when
  ghostcite's answer holds no verdict.** It read ghostcite's JSON with
  defaults, so an answer without a `findings` list (an error object, another
  tool named `ghostcite`, a changed schema) printed "0 finding(s)" and exited
  0. Such an answer is now an error (exit 1) that quotes it, and a count the
  summary leaves out prints as `?` rather than `0`. Every ghostcite release
  from 0.1.0 to 0.6.5 prints both halves, so its answers read as before.
- **`figcite corpus build` no longer skips papers whose DOI is in Zotero's
  DOI field.** It read the library snapshot as if it were raw Zotero API
  items, so it found a DOI only where an item's url was a doi.org link. Every
  other paper got no outcome at all, not even "not open access", and the
  count it printed was short by the same number.
- **PDF commands no longer print PyMuPDF's deprecation notice.** figcite
  imported PyMuPDF by its deprecated `fitz` alias, so `images`, `grab`,
  `pending` and the rest printed "The `fitz` API is deprecated" above their
  own output: on stdout with PyMuPDF 1.2x, and as a two-line `FutureWarning`
  on stderr with PyMuPDF 2, which is what `pip install figcite` installs
  today. It now imports `pymupdf`, and falls back to `fitz` only on a
  PyMuPDF too old to have that name.
- **Input figcite did not write no longer crashes or hangs it** (issue #11,
  found by fuzzing):
  - A record from a sidecar, a manifest line, an apply-manifest `.json` or a
    PNG chunk is type-checked when it is read. A wrong-typed field
    (`"doi": [null]`, `"authors": [[]]`, `"url": true`, ...) made the record
    unreadable instead of crashing `figcite bib`, `audit`, or the success
    line of `tag`/`grab`/`confirm`. JSON `null` in a text field still loads,
    as the empty default.
  - `figcite grab` refuses `--dpi` of 0 or less, a `--rect` holding
    `nan`/`inf`, an empty or inverted `--rect`, and a `--rect` entirely off
    the page, with a message saying which. Before, some of these rendered a
    wrong image and reported success, and the rest failed with a MuPDF
    internal error.
  - A very long window title with no `.pdf` in it no longer stalls `watch`:
    finding the PDF name in a title is now linear in the title's length
    (50,000 characters took ~5 s per snip).
  - A corrupt or truncated PNG reads as "no embedded record" instead of
    raising, and two image hashes that are not hex compare as "incomparable"
    instead of raising.
- **A PubMed Central lookup that got no answer is no longer reported as "no
  PubMed/PMC id"** (issue #19, found by mutation testing). When NCBI's ID
  converter replied without a `records` list, figcite took the reply to mean
  "this article has no DOI" and said the page's URL held no PubMed/PMC
  identifier. It now reports `LOOKUP FAILED ... retry`, as a PubMed (PMID)
  lookup already did when its reply was missing the expected record.
- **`figcite search` says what failed when CrossRef's reply is not a list of
  works** (issue #19, found by mutation testing). A reply with status 200
  that was a page of HTML, or JSON without `message.items`, ended the search
  with `error: Expecting value: line 1 column 1 (char 0)` or
  `error: 'message'`, and nothing to say which lookup had failed. It now
  reads `error: CrossRef search failed: ...`, as it already did when CrossRef
  refused the search or could not be reached. For a clipboard capture, the
  `LOOKUP FAILED` line for such a reply now says "CrossRef search failed:"
  twice, as it already does for every other failed CrossRef search.
- **`figcite --help` says that `audit` takes a `.pdf` as well as a `.pptx`**
  (issue #19, found by mutation testing). The command's one-line summary
  still read "report provenance coverage of a .pptx", though `audit` reads a
  PDF deck just as it reads a `.pptx`. Only the help text changed.
- **A failed `figcite autostart install` no longer empties the launcher
  already in Startup** (issue #19, found by mutation testing). The launcher
  must be ASCII. When its text held a path that is not (a `FIGCITE_HOME` or
  home folder with an accented name), install opened the existing
  `figcite-watch.vbs` before finding that out, and left it empty. The empty
  file runs at every logon and starts nothing. Install now fails before it
  touches the launcher or the log folder. The error is the same, and an
  ASCII install is unchanged.
- **A snip from a browser whose history figcite cannot read is told so
  whenever its page is not found** (issue #19, found while testing for
  surviving mutants). For a snip from Edge, Chrome, Brave, Opera or Vivaldi
  whose page was not in Firefox's history, the reason named the browser and
  then still suggested that private-browsing windows leave no history, which
  is not why. When Firefox's history could not be copied, the reason said
  only that, and did not name the browser. Both now say that figcite reads
  only Firefox's history. A snip from Firefox is still told about private
  browsing.
- **Two `figcite grab` runs at once no longer file each other's crops**
  (issue #19, found by mutation testing). Without `-o`, every run cropped
  into the same scratch file, `tmp-crop.png` in figcite's data directory. A
  grab started while another was waiting on CrossRef overwrote it, so the
  first filed the second's pixels under its own DOI and exited 0, or, if the
  second had already filed and deleted the file, failed with "No such file
  or directory". Each run now crops into a file of its own,
  `tmp-crop-<random hex>.png`. A run that fails after cropping (CrossRef
  unreachable, a DOI CrossRef does not know, Ctrl-C) deletes it; before, it
  was left as `tmp-crop.png` until the next grab overwrote it. A crop kept
  because the PDF names no DOI is still left where the message says, now
  under its own name, so repeated runs each keep one instead of overwriting
  a single file: delete them when done. With `-o`, nothing changes.
- **`figcite apply` no longer writes its manifest over your own files**
  (issue #19, found by mutation testing). The manifest is documented as
  `deck.cited.csv` / `.json`, named after the cited copy, but it was written to
  `deck.csv` / `deck.json` beside the deck, replacing any file of that name,
  and the run exited 0. Decks and PDFs both did it, with or without `-o`: the
  README's own `figcite apply board.pdf -o board.cited.pdf` wrote `board.csv`
  and `board.json`. The manifest is now named after the output, as documented
  (`deck.cited.csv` / `.json`, or `<name>.csv` / `.json` for `-o <name>.pptx`),
  so anything that read `deck.csv` after `apply` must read `deck.cited.csv`.
  An explicit `--manifest` is used as before. Manifests an earlier version
  wrote keep their old names; nothing moves or deletes them.
- **On a PDF, `figcite apply` now names both halves of the manifest it
  wrote** (issue #19), as it always has for a deck. It printed the CSV's path
  and never the JSON's, the half `figcite bib` reads.
- **A Europe PMC reply that held no answer is no longer reported as "not in
  Europe PMC"** (issue #19, found by mutation testing). When Europe PMC
  answered a batch of DOIs with a body that held no `resultList.result` list
  (an error object, a changed format), `figcite corpus build` took it to mean
  that Europe PMC knew none of them and reported each `not-in-europe-pmc`,
  which suggests the DOI is wrong. It now reports each
  `FAILED ... lookup did not complete`, as it does when the request itself
  fails. A body of `null`, or a `null` among the results, used to fail every
  DOI in the build with `DOI lookup failed`, including those Europe PMC had
  already answered; now only the DOIs of that one batch fail.
- **On a `.pptx` whose every picture is unsourced, the credits slide's warning
  is no longer pushed down by a blank line** (issue #19, found by mutation
  testing). With no credit entries above it, the "⚠ N image(s) ... have no
  recorded source" line went into a second paragraph under an empty first
  one, which takes the template's default size (18 pt in a stock deck) rather
  than the 11 pt the credits use. The warning is now the first line.
- **On a PDF, a figure that overhangs the page no longer loses its caption
  off the page's edge** (issue #19, found while killing `pdfdeck._caption`'s
  surviving mutants). The caption box was taken from the image's own edges.
  For a photo placed past the page's bottom edge (a full-bleed slide image),
  the caption was drawn below the page, where nothing shows it. Past the left
  edge, the caption lost its first characters. For a narrow image at the right
  edge, it lost its last ones, often the DOI. None of these raised an error. The
  caption is now placed against the part of the image that is on the page,
  and kept on the page. A narrow image near the right edge gets its caption
  moved left, so the caption's left edge no longer lines up with the image's.
  Figures wholly on the page are captioned exactly as before.
- **A candidate number of -1 is refused, not read as the last candidate.**
  `figcite confirm` already refused `--pick -1`, but the web UI's Confirm
  (and anything else calling figcite's confirm directly) took -1 as "the last
  candidate" and filed the capture under a DOI nobody picked. It is now
  answered with "no candidate -1".
- **Two confirms of one filed capture no longer both succeed.** In
  `figcite ui`, confirming a filed capture (`m0`, ...) from two tabs at once
  told both that their citation was filed, and the manifest kept whichever
  wrote last. The second is now refused as "no pending item", as it already
  was for a capture still in staging.
- **A confirm stopped after filing no longer leaves the capture pending.**
  If clearing the staging folder failed after a capture was filed (a file
  held open by the watcher or a virus scanner) or was cut short by Ctrl-C,
  the capture stayed in `figcite pending`, and confirming it again filed a
  second copy of the image. It now leaves the queue once it is filed. Its
  leftover files stay in the staging folder, beside a `.filing.json`, until
  removed by hand.
- **Skip in `figcite ui` always moves a card to the back.** Skipping a card
  that had been skipped before left it in front of cards skipped since, so
  once every card had been skipped, Skip did nothing.
- **Dismissed captures that record only a local time are listed in capture
  order too.** The earlier fix sorted on the UTC time alone, so captures
  with only the local time each line shows were still listed by content
  hash. They now take their place by that time. The `dN` numbers of such
  dismissals change once; run `figcite pending` before
  `figcite dismiss --undo dN`.
- **A malformed article folder name is no longer read as a version.** `PMC7..1/`
  counted as version 1 of PMC7.

### Packaging

- Python 3.11+ (`requires-python = ">=3.11"`). Pillow 13, the release that
  fixes the open Pillow advisories, needs 3.11, so the lock now pins it for
  every install instead of leaving 3.10 on 12.3.0. On 3.10, pip keeps
  resolving to 0.2.2.

## 0.2.2 (2026-09-11)

First release on PyPI; the repository goes public with it.

### Packaging

- PyPI metadata: long description from the README, author, classifiers,
  project URLs. README images point at absolute GitHub URLs so PyPI renders
  them; install lines are `pip install figcite`.
- The pre-push hook and README no longer explain themselves in terms of a
  private repo's Actions quota; the hook stays because it is the right shape
  for a one-developer project, not because minutes cost money.

## 0.2.1 (2026-09-10)

### Fixed

- **The deck screen showed "(image unavailable)" for every figure matched by
  its embedded metadata** -- the most common match a tagged deck produces.
  `embed` serialises the record into the PNG and only then hashes the finished
  file, so the copy inside the image has `sha256 == ""`; `read_embedded`
  returned it verbatim and the UI built a thumbnail ref of `sha:` with nothing
  after the colon. The reader now stamps the blob's own hashes on the record,
  as the JPEG branch always did. Found while screenshotting the UI for the
  README; the same demo deck audited "(image unavailable)" on its one sourced
  slide.

### Docs

- README rebuilt around the user's path, with a command reference checked
  against `--help`, two diagrams, six screenshots shot against an isolated demo
  home, and a CC BY credit for the one borrowed figure.

## 0.2.0 (2026-09-10)

Suite 1203 non-live + 30 live.

### Added

- **`figcite dismiss`** — a persistent terminal state for a capture that is
  NOT attributable, with a required reason; `--undo` restores it. Every other
  verb attaches provenance, so a stray snip of a blank region had no way out
  of `pending`. Dismissal sits beside `confirmed`, never inside it: a dismissed
  record carries no citation and can never read as sourced.
- `figcite --version`, read from the installed package metadata so the
  version is declared once, in `pyproject.toml`.
- `LICENSE` (MIT) and the matching `license` field; a repo with no license file
  is not permissive by default.

### Fixed

- **A featureless image was a confident false dhash match.** A flat fill or a
  monotonic gradient hashes to all zeros, which sits close to many corpus
  hashes. `corpus.can_compare_dhash` existed and was correct but was never
  called at two of the three sites where a distance becomes a verdict
  (`match.by_dhash`, `store.find_similar`). Both now decline instead of naming
  a figure at random. The test puts a blank row in the CORPUS as well as the
  query, because an all-textured corpus made the first version pass against
  the broken code.
- 15 pyright and 7 ruff findings; both now run in the pre-push gate. One was
  real: `register --this-work` typed its detail dict as `str`-valued, so the
  deliberate `git_commit: None` for "git did not answer" was a type error.

### Not a bug, checked

- A snip from the Microsoft Teams web app produced the CrossRef candidate
  "Introduction: Microsoft Teams" (score 37.3). Audited as junk; it is not.
  That is a real Apress book chapter whose title exactly matches the tab
  title, offered as a candidate the user must pick explicitly, which is the
  contract. The number beside it is CrossRef's unnormalised relevance score
  and says nothing about whether the page was a paper. Left as is: the
  discriminator that would help is the tab's URL, not its title, and a
  domain list is the open-set guard this file already refuses to carry.

### Milestones folded into 0.2.0

### `whereis` in the browser (2026-08-20)

Branch `feat/whereis-web`. Suite 383 -> 404 non-live + 28 live.

#### Added

- **A "Where is" tab in `figcite ui`.** `service.whereis()` was built as the
  one entry point both front ends call and only the CLI ever called it, while
  its sibling `service.duplicates()` did reach the browser. The asymmetry was
  a stop, not a policy.
- `POST /api/whereis`, allowlisted to `{"ref"}` through `_fields` like every
  other route. Read-only, so it does not take `_LOCK`.
- `tests/test_webui_whereis_browser.py` — the screen driven by a real
  chromium. The node tests execute the renderer and can say nothing about
  whether the page ever calls it: a tab that never reveals its section, or a
  button never wired to a listener, passes all of them. Skipped when
  playwright is absent, matching how the node tests skip without node.

#### Fixed

- **The CLI dropped its leads on a no-match, and mixed them in on a match.**
  `service.whereis` returns open tabs on EVERY verdict — it ranks them last,
  it does not withhold them — but `cmd_whereis` only read `matches` inside its
  `match` branch. So a no-match discarded leads the service had just produced,
  while a match listed them as numbered items beside the pixel hit, under a
  heading inviting the user to cite any of them by DOI. Both front ends now
  separate evidence from leads, print leads on all three verdicts, and offer
  `confirm` only when something was actually found.

  An unlabelled candidate falls to the lead side: promoting an unknown thing
  to evidence is the error that costs something.
- **A score with no unit, and half the time the wrong one.** `by_dhash`
  scores a hamming distance (0 is perfect); `by_orb` scores inlier count
  (higher is better). Both front ends printed the bare number, so the same
  digit meant opposite things depending on the matcher. `Match` now carries a
  `score_label` written by the matcher that produced it — "hamming 0",
  "71 inliers" — and the guard is an AST check that every `Match(...)` built
  in `match.py` supplies one, so a matcher added later cannot inherit
  whichever unit a front end hard-coded.
- **A dhash score of 0 rendered blank.** `esc(m.score || "")` — and a dhash
  score is a hamming distance, so 0 is a perfect match, the strongest result
  the screen can report. Found by putting the real corpus through the real
  route; every unit test passed because they all asserted on the DOI.

#### Notes

- `service.whereis()` now marks each candidate `evidence: true|false`. The
  browser must not derive that from `source in {"dhash","orb"}` — a list of
  names standing in for an open set, where adding a third matcher silently
  demotes its every hit to a lead.
- Open tabs render in their own block, below the pixel matches and labelled
  as leads. They are returned even when the corpus search found nothing, so a
  screen that listed them together would dress an absence as an answer.
- Eight mutants, all killed: collapsing evidence and leads into one list,
  no-match wearing the could-not-decide wording, a reason-less
  could-not-decide, a tab claiming to be evidence, an unwired button, a
  `show()` that does not know the section, a blanked failure box, and the
  score fix reverted.

### Figure corpus and reverse sourcing (2026-08-20)

Branch `feat/figure-corpus`, 17 commits. Suite 258 -> 383 non-live + 28 live.

#### Added

- `figcite corpus build` / `corpus status` — indexes the open-access figures
  of the papers already in your library via Europe PMC and the PMC Open Data
  bucket, with captions and licences. Every DOI produces an outcome
  (`indexed`, `not-in-europe-pmc`, `no-pmc-copy`, `not-open-access`,
  `failed`), because a coverage count without reasons hides the bug. Measured
  on a 535-DOI library: 226 indexable (42%).
- `figcite whereis <image>` — which paper is this figure from? dhash first,
  ORB second for crops, open browser tabs last and always ranked below any
  pixel match. Answers `match` / `no-match` / `could-not-decide`, never two of
  the three, and a `could-not-decide` always carries its reason.

  Measured against figures fetched from an INDEPENDENT source (the publisher's
  own render, not the bytes already in the index): **whole figures 8/8
  correct, 4/4 correctly declined; cropped panels 2/12.** Crop retrieval does
  not work and is not claimed to.

  An earlier draft of this entry read "11 matched, 1 declined, 0 wrong" for
  crops. That measurement was circular: it cropped the corpus's own bytes, so
  query and index sat at a scale ratio of 1.0 — the one condition under which
  the failure cannot appear. Retracted rather than quietly deleted, because
  the number was published here and why it was wrong is the useful part.

- `figcite/corpus.py`, `figcite/match.py`, `figcite/pmc.py`.
- ORB descriptors _and keypoints_ cached at build time — 4.6x faster queries.
  Keypoints matter: RANSAC cannot fit a homography without the coordinates,
  and they are not recoverable from descriptors.
- Duplicate detection on the deck audit — a figure credited to one paper that
  also appears under another DOI is flagged on its row. Reports only.
- `tests/test_pmc_live.py` — the real Europe PMC and S3 boundary, the only
  test that would notice PMC changing its published layout.

#### Fixed

- **One failing request no longer erases every other answer.** A single
  transient 504 on batch 3 of 67 made all 535 DOIs report `failed`, because
  the error boundary enclosed the whole lookup loop rather than one request.
  `lookup_dois` now survives a bad batch and names the DOIs it could not
  reach, and those are reported `failed`-with-reason, never
  `not-in-europe-pmc` — an outage must never read as an absence.
- Bounded retries on transient HTTP codes (429/500/502/503/504) only.
- `python -m figcite.cli` printed nothing and exited 0.

#### Notes

- `opencv` is optional (`pip install 'figcite[match]'`). Without it, crops
  cannot be matched; everything else works.
- Mutation testing found that the two featureless-image guards each masked the
  other, so removing either left the suite green. Their real coverage is the
  mirrored near-flat cases, now pinned.

### Web UI and service layer (2026-08-18)

Branch `feat/web-ui`, 35 commits. Suite 130 -> 258 passing.

#### Added

- `figcite/service.py` — one implementation of "attach a citation to an
  image", consumed by both front ends. `pending_items`, `confirm`, `skip`,
  `audit`, `apply`, `thumbnail`. Structured returns; no printing, no argparse,
  no HTTP.
- `figcite ui [--open]` — a loopback web UI with two screens: **Pending**
  (thumbnail, context line, candidates as radio options, confirm/own-work/skip)
  and **Deck** (per-picture match status, how it matched, licensing badge,
  RETRACTED flag, apply).
- `figcite/web.py` — stdlib `ThreadingHTTPServer` JSON API bound to 127.0.0.1,
  with `Host` and `Origin` allowlists on every verb and a per-route field
  allowlist. Refuses to start if the port is taken rather than selecting
  another; two servers writing one manifest is a corruption path.
- `crossref.REUSE_VERDICTS` — the reuse verdicts as one enumerable set, with a
  membership assertion in `classify_reuse`.
- A parity test asserting the browser and the CLI produce field-identical
  records for the same choice, so the two doors cannot drift.

#### Changed

- `cmd_pending` and `cmd_confirm` are printers over `service.py`. Every other
  `cmd_*` is untouched and the pre-existing CLI tests passed unmodified.
- `slug`, `library_dest`, `finalize`, `record_for` moved to `figcite/_actions.py`
  with printing stripped out.
- The push gate (`.githooks/pre-push`) now covers the web server: 210 -> 239
  non-live tests.

#### Fixed

- **Arbitrary file write via `/api/confirm`.** Client JSON was splatted into
  `service.confirm(**payload)`, exposing the `out=` destination path; a POST
  overwrote the target and returned `{"ok": true}`. Fixed by removing the splat
  shape, not by filtering the one field.
- **DNS-rebinding read exposure.** GET routes sat outside the Origin guard with
  no `Host` check, so a rebound page could read capture titles and figure bytes.
- **Every licence badge rendered blank** on a real deck: `Record.reuse` defaults
  to a sentinel `classify_reuse` never emits, and blank reads as "fine". Badge
  fallback is now structural.
- **`confirm` could file an uncited record.** With no `--doi`, `--pick`, or
  `--cite`, the staged capture was cleared while nothing citable was written.
- Self-inflicted serialization: `confirm` held a write lock across a CrossRef
  call, blocking unrelated requests for up to 25s. The lock now covers state
  mutation only.

#### Deferred

- **SP2** — Europe PMC figure index for reverse sourcing and duplication
  detection.
- **SP3** — deck-usage index ("where have I used this figure").
- Deck-screen inline resolve; "newest first" pending order; per-test
  `FIGCITE_HOME` isolation.

## 0.1.0 (initial development)

- DOI/citation provenance carried from screen capture through to slides:
  embedded PNG `tEXt`/XMP and JPEG EXIF, a sidecar `<image>.figcite.json`, and
  a central manifest keyed by both sha256 and perceptual dhash.
- Automatic grounding for browser snips: foreground window title -> browser
  history row -> URL -> DOI -> CrossRef, with Zotero consulted before CrossRef.
- `audit` and `apply` over `.pptx` and PDF decks; apply never overwrites its
  input.
- A standalone clipboard watcher, one per staging dir, that waits for the
  capture sidecar rather than trusting the announced path.
- Register existing images without modifying them; self-register generated
  plots; hand off to `ghostcite`.
