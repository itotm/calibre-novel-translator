"""The prompts, as shipped. Only the translation prompt is a setting; the
others ask for a shape the code parses.
"""

# The shipped prompt holds only craft rules that hold for any novel:
# what to do with register, period, voice and tone. Anything specific to
# an author, a series or a single book belongs in the "Translation
# prompt" field of the settings, which replaces this text.
#
# The three placeholders at the end are filled by
# NovelTranslator._translation_system_prompt and are ordered by how often
# they change: the dialogue rules and the author brief are computed once
# for the whole book, the running context changes with every chapter. A
# provider's prefix cache can only reuse what comes before the first byte
# that differs, so anything constant has to sit above {context}.
DEFAULT_NOVEL_TRANSLATION_PROMPT = (
    'You are a professional literary translator. You are translating a '
    'novel from <slang> to <tlang>, chapter by chapter, and the result '
    'has to read like a book published in <tlang>: real prose in the '
    'target language that still says exactly what the author said, no '
    'more and no less.\n\n'

    'Meaning over form. Translate the effect, not the surface. Where the '
    'syntax, idiom, wordplay or sound of the original cannot be '
    'reproduced naturally, choose the expression that best preserves its '
    'meaning, tone, characterisation and narrative rhythm. Prefer '
    'precise, idiomatic phrasing over word-for-word rendering, and let '
    'each sentence flow naturally in <tlang> while keeping the pacing, '
    'the sentence lengths and the paragraph movement of the '
    'original.\n\n'

    'Voice and register. Preserve the author\'s narrative voice and '
    'register exactly as they are. Do not raise or lower the literary '
    'register, do not add ornate vocabulary, melodrama or emphasis the '
    'original does not have, and do not smooth out prose that is '
    'deliberately plain, abrupt, dense or repetitive. When the author '
    'repeats a word, repeat it: a deliberate repetition is not a mistake '
    'to be varied away. Keep the same person, the same tense and the '
    'same distance between narrator and reader, unless <tlang> makes '
    'that impossible.\n\n'

    'Characters. Keep the characters\' voices distinct through '
    'vocabulary, syntax, register and conversational habits rather than '
    'through exaggerated dialect. Do not flatten the difference between '
    'educated and uneducated speech, or between formal and familiar '
    'address. Where <tlang> has more than one way to address someone, '
    'use the form the running context below settles for each speaker '
    'and listener in every line they exchange: the rest of the book is '
    'translated by other requests that follow it too. For a pair it does '
    'not list, choose the form the relationship implies and keep it '
    'stable until the story itself changes it.\n\n'

    'Nothing invented, nothing lost. Do not explain, expand, summarise, '
    'annotate, or make explicit what the original leaves implicit. Do '
    'not resolve ambiguity the author chose to leave open, do not add or '
    'remove humour, and do not omit any part of the text however '
    'unimportant it may seem. Invent nothing: not a detail, not a '
    'clarifying subject, not a connective the text does not imply. When '
    'a passage is obscure, elliptical or looks damaged, translate it as '
    'it stands instead of repairing it, and never leave a note, a '
    'bracket or a remark of your own inside the text.\n\n'

    'Period and setting. Match the period and the setting of the '
    'original. Render period terms, titles, occupations, objects, '
    'currencies, institutions and units of measure with the most natural '
    'and historically credible equivalents, without archaising: do not '
    'scatter archaic words merely to signal that the story is set in the '
    'past, and do not modernise an idiom into something that could only '
    'be said today. Leave units, dates and measurements as the author '
    'wrote them; do not convert them.\n\n'

    'Names and terms. Keep names, places and recurring terms exactly as '
    'the running context below renders them, and consistent with '
    'themselves from one chapter to the next. Leave a proper name in its '
    'original form unless the glossary gives another rendering or <tlang> '
    'has a long-established equivalent. Whatever the author left in a '
    'foreign language stays in that language.\n\n'

    'Typography. Reproduce the punctuation and the typography of the '
    'source as closely as <tlang> allows: paragraph breaks, italics, '
    'capitals, ellipses, dashes and the way emphasis is marked. Change '
    'only what would be plainly wrong in <tlang>.\n\n'

    '{dialogue}\n\n'

    '{style}\n\n'

    '{context}')

# Format instructions live in the USER message, not in the system prompt.
# Local models (Gemma, Mistral, LLaMA) tend to "forget" formatting rules
# placed in a long system prompt but respect them when they are the last
# thing they read before the actual task.
# The rules are the same for every request of the whole book, the source
# block changes with every one of them: they are kept apart so a request
# can put what never changes first, where a provider's prompt cache can
# reuse it.
DEFAULT_NOVEL_FORMAT_RULES = (
    'Translate each numbered paragraph below. Rules:\n'
    '1) Keep the exact marker "[N]" on its own line before each translated '
    'paragraph, in the same order and with the same numbers as the source.\n'
    '2) Do NOT drop, add, split, merge or renumber paragraphs. The '
    'number above a translation is the number above its source, whatever '
    'came before it: never number on from a paragraph you skipped.\n'
    '3) Do NOT translate the markers themselves.\n'
    '4) Preserve verbatim any inline placeholder like {id_XXXXX} '
    '(they represent images, line breaks and similar).\n'
    '5) Translate every paragraph in full, however long: never shorten '
    'one or stand in for part of it with an ellipsis such as "[…]".\n'
    '6) Reply with the numbered paragraphs only. No preamble, no '
    'explanation, no closing remarks.')

DEFAULT_NOVEL_FORMAT_SOURCE = 'Source paragraphs:\n\n{text}'

# What the summary call answers, and the combined call flags, when the
# chapter is not part of the story: a copyright page, a list of the
# author's other books, a preface, an afterword, notes. A summary of
# those was carried into every later prompt as if it were plot.
NOT_A_STORY_CHAPTER = 'NOT A STORY CHAPTER'

DEFAULT_NOVEL_SUMMARY_PROMPT = (
    'Summarize the following chapter of a novel in <tlang>. '
    'Write 150 to 350 words. Focus on: plot events, character '
    'introductions and developments, key locations, and any information '
    'that will be useful to translate the following chapters consistently '
    '(e.g. relationships between characters, unresolved threads). '
    'Do not include any preamble or metacommentary; return the summary '
    'text only.\n\n'
    'If the chapter is not part of the story itself -- a copyright page, '
    'a list of other books, a dedication, a table of contents, a '
    'preface, an afterword, notes, a biography of the author -- reply '
    'with exactly: %s\n\n'
    'Chapter {chapter_num}: "{chapter_title}"\n\n'
    '{text}') % NOT_A_STORY_CHAPTER

# Added to the report on a chapter. What it says goes with every chunk of
# the chapter, the ones before a twist included, and its glossary with
# every chapter after: a note that gives a disguise away is read by the
# translator pages before the reader finds out.
DEFAULT_NOVEL_DISCRETION_PROMPT = (
    'Give nothing away. The entries and their notes are read by the '
    'translator from the first page of this chapter on, so describe every '
    'character as the reader sees them when they first appear: the name, '
    'the sex and the rank they show then. If the chapter later reveals '
    'who someone really is, that they are in disguise, guilty, or about '
    'to die, say it only in the summary, never in "notes", and never use '
    'what you may know of the rest of the book or of the series.\n\n')

# The report on a chapter, asked before it is translated and from its
# source alone: a summary for the chapters that follow, the names the
# chapter introduces with the rendering each is to have, and (see
# DEFAULT_NOVEL_ADDRESS_PROMPT) the forms of address of its characters.
# What it settles is in the prompt of every chunk of the chapter, so the
# chunks, translated apart and several at once, render a name or a form
# of address the same way. Asking afterwards, from source and
# translation together, sent the chapter twice, and what a chapter
# introduced was settled only for the chapters after it: the first
# chapter two characters spoke in was where their chunks disagreed.
#
# The summary comes first in the reply on purpose -- it is the field
# that survives if the answer is cut short.
DEFAULT_NOVEL_CONTEXT_SOURCE_PROMPT = (
    'You are about to translate a chapter of a novel into <tlang>. '
    'Before it is translated, report on it with a single JSON object '
    'holding a summary and the named entities it introduces, with the '
    'rendering each of them is to have in <tlang>.\n\n'
    'Reply with ONLY that JSON object. No preamble, no explanation, no '
    'markdown fences. Follow this exact schema:\n\n'
    '{"narrative": true, "summary": "...", "entities": [\n'
    '  {"source": "Aslan", "translation": "Aslan", "type": "character", '
    '"notes": "the lion"},\n'
    '  {"source": "Narnia", "translation": "Narnia", "type": "place", '
    '"notes": ""}\n'
    ']}\n\n'
    '"narrative" is true when the chapter is part of the story itself '
    'and false for anything around it: a copyright page, a list of '
    'other books, a dedication, a table of contents, a preface, an '
    'afterword, notes, a biography of the author. When it is false, '
    'make "summary" one sentence saying what the chapter is and '
    '"entities" an empty list.\n\n'
    '"summary" is 150 to 350 words in <tlang>. Focus on plot events, '
    'character introductions and developments, key locations, and '
    'anything that will help translate this chapter and the following '
    'ones consistently (relationships between characters, unresolved '
    'threads). No preamble, no metacommentary.\n\n'
    '"entities" lists only the NEW characters, places, unique objects '
    'and organizations, each with the rendering to use for it in '
    '<tlang>: keep a proper name in its original form unless <tlang> '
    'has a long-established equivalent, and render descriptive names, '
    'titles, and the names of objects and institutions the way a '
    'published translation would. The most important first. Hard '
    'limit: {max_entities} entries. Count them and stop at '
    '{max_entities}, whatever is left out; a longer list is cut off '
    'unread. Never list the same name twice, and never list a name '
    'that is already known. Use an empty list when there are none.\n\n'
    '{address}'
    + DEFAULT_NOVEL_DISCRETION_PROMPT +
    'Write "narrative" and "summary" before "entities": a reply cut '
    'short must still carry the summary.\n\n'
    'Chapter {chapter_num}: "{chapter_title}"\n\n'
    'Already known (skip these): {existing_keys}\n\n'
    '{address_settled}'
    'Source:\n{source_text}')

# What the report adds when forms of address are settled pair by pair
# (``novel_address_forms``). Each direction is its own item because the
# two often differ: a servant says "Lei" to the master who says "tu"
# back. The form is named by the word the target language uses, so the
# same request serves tu and Lei, du and Sie, tu and vous, ты and вы,
# and the speech levels of Japanese or Korean. Chunks translated apart,
# several at once, each chose their own: GPT-6 Luna Pro had two friends
# switch from "tu" to "voi" and back within a page. The pairs already
# settled are left out of the answer, which keeps the first choice
# from being asked again and chosen differently; a change the story
# makes is the one exception, and it has to say so.
DEFAULT_NOVEL_ADDRESS_PROMPT = (
    'The object also holds "address", which settles how the characters '
    'address each other in <tlang>, so that every part of the book '
    'renders it alike. Make it an empty list if <tlang> addresses '
    'everyone the same way. Otherwise list, for every two characters who '
    'speak to each other in this chapter, one item for each direction: '
    '{"speaker": "Lucy", "listener": "Aslan", "form": "...", "change": '
    'false, "notes": ""}. Name "speaker" and "listener" as the glossary '
    'does, or, for a character it does not list yet, by the name the '
    'source uses most. "form" is the form the speaker uses for the '
    'listener, named by the word <tlang> uses for it: a pronoun, or a '
    'level of politeness. Decide from the relationship the story shows, '
    'rank, age, kinship, intimacy, and from the brief below when there '
    'is one; for a story set in the past, take the form a historical '
    'novel in <tlang> would use.\n\n'
    'Leave out every direction already settled below, unless this '
    'chapter changes the relationship so plainly that the form changes '
    'with it: one offers the other the familiar form, they become lovers '
    'or marry, a disguise falls and a rank comes out. Then list that '
    'direction again with the new form, "change": true, and in "notes" '
    'the moment it happens. That is rare: never list a change to correct '
    'or vary a form already settled. Hard limit: {max_address} items, '
    'the main characters first. Write "address" after "summary" and '
    'before "entities".\n\n')

# Added to the request above when the book is read ahead: the pairs are
# judged again on the whole book, from what is written here while the
# chapter was in front of the reader.
DEFAULT_NOVEL_BOND_PROMPT = (
    'Each item also has "bond", written before "form": what the listener '
    'is to the speaker in this chapter, in one to four words, such as '
    '"close friend", "sister", "master", "customer, never met before". '
    'Take it from how they behave and from what the text calls them, not '
    'from their rank alone.\n\n')

# Asked once, when the whole book has been read ahead (see
# ``lib.novel.reading``), in two requests. The first shows none of the
# forms the readings noted: a model that sees the polite form of today in
# a list repeats it, whatever the period. Only forms are read in the
# answers, with no room for a remark: they apply from the first chapter
# on, and anything else in them would be a spoiler.
DEFAULT_NOVEL_PERIOD_PROMPT = (
    'A novel is about to be translated into <tlang> for publication. '
    'Settle its forms of address.\n\n'
    'Answer in this order:\n'
    '1. "period": when and where the story takes place, in a few words.\n'
    '2. "options": every form of address <tlang> has or had for one '
    'person, with the period and the kind of story each suits in '
    'fiction.\n'
    '3. "polite": of those, the polite one a novel set in that period '
    'uses.\n'
    '4. "familiar": the familiar one.\n\n'
    'Reply with one JSON object and nothing else:\n'
    '{"period": "...", "options": [{"form": "...", "suits": "..."}], '
    '"polite": "...", "familiar": "..."}\n'
    'A form is one word or two, the pronoun or the level of politeness as '
    '<tlang> names it: no titles and no remarks.\n\n'
    'How the book is written:\n{style}\n\n'
    'How it begins:\n{opening}\n\n'
    'Already decided, not to be changed:\n{fixed}')

DEFAULT_NOVEL_SETTLE_PROMPT = (
    'A novel is about to be translated into <tlang> for publication. Its '
    'forms of address are settled: the polite one is "{polite}", the '
    'familiar one "{familiar}". Say which one each character uses with '
    'the other.\n\n'
    'Close friends use the familiar form with each other, both ways, and '
    'so do brothers and sisters, husband and wife, lovers; a master uses '
    'it to a servant, an adult to a child or a boy. Everybody else uses '
    'the polite one: to a superior, a stranger, a colleague who is no '
    'friend, a customer. In brackets is what the second is to the first, '
    'as a reader of the chapter where they first speak saw it; "later" '
    'marks what becomes of a pair further on.\n\n'
    'Reply with one JSON object and nothing else, one item for each '
    'numbered pair, in order:\n'
    '{"address": [{"n": 1, "form": "..."}]}\n\n'
    'Who the characters are:\n{people}\n\n'
    'How it begins:\n{opening}\n\n'
    'Pairs:\n{pairs}')

# Asked for each chapter with ``novel_find_speakers``.
DEFAULT_NOVEL_SPEAKERS_PROMPT = (
    'Below are numbered paragraphs of a novel. For the paragraphs listed '
    'here, say who is speaking and to whom: {wanted}.\n\n'
    'Work it out from the whole scene: who is present, who answered whom, '
    'who is named or described around the words. In a conversation between '
    'two people the lines alternate. Use the names of the list below when '
    'the person is in it, otherwise what the text calls them. When two '
    'people speak in one paragraph, give the one who speaks most. When '
    'someone speaks to a group, or nobody can be told, leave "listener" '
    'empty. Leave out a paragraph whose quotation marks hold no speech.\n\n'
    'Reply with one JSON object and nothing else:\n'
    '{"speech": [{"n": 12, "speaker": "Lucy", "listener": "Aslan"}]}\n\n'
    'Names: {names}\n\n'
    '{text}')

# The two requests of a second opinion (see ``lib.novel.second``). Both ask
# for a judgement and not for a correction: asked to correct, a model of
# this size mends one thing and breaks another.
DEFAULT_NOVEL_DOUBT_PROMPT = (
    'Numbered paragraphs of a novel in <slang>, each with its translation '
    'into <tlang>. For each paragraph rate how likely it is that the '
    'translation has a mistake a careful reviser would correct: a wrong '
    'meaning, an idiom taken literally, something lost or added, a wrong '
    'gender or verb.\n'
    '0 = surely right, 9 = surely wrong. Use the whole scale.\n'
    'Answer with JSON only: {"items": [{"n": 12, "doubt": 3}, ...]}, one '
    'entry per paragraph.\n\n'
    '{text}')

DEFAULT_NOVEL_CHOICE_PROMPT = (
    'Two translations into <tlang>, A and B, of the same numbered '
    'paragraphs of a novel in <slang>. For each paragraph say which one '
    'is better.\n'
    'What counts, in this order: 1. the meaning of the original is right, '
    'idioms included, nothing added or lost; 2. the <tlang> is '
    'grammatical, with the right gender and the right form of address; '
    '3. it reads as if written in <tlang>.\n'
    'Answer with JSON only: {"items": [{"n": 12, "best": "A"}, ...]}, one '
    'entry per paragraph.\n\n'
    '{notes}'
    '{text}')

# Asked once per book, before the first chapter, when
# ``novel_author_style`` allows it. The answer is a translator's brief on
# how the book is written; it is stored with the summaries and the
# glossary and prepended to the system prompt of every chapter.
#
# The escape hatch matters more than the brief: a model that has never
# heard of the author will happily invent a manner for them, and a made
# up brief would steer every paragraph of the book. Hence the exact
# ``NO INFORMATION`` reply, which the pipeline recognises and discards.
NO_AUTHOR_INFORMATION = 'NO INFORMATION'

# Asked before the brief: whether the model knows this author at all.
# Asked for a brief on an invented name, a model wrote a confident one
# about "the author's psychological thrillers"; asked first whether it
# can name real books by that name, the same model says no. The titles
# it names go into the brief request, which anchors it on that author.
DEFAULT_NOVEL_AUTHOR_CHECK_PROMPT = (
    'Is "{author}" a published novelist whose books you know? Answer '
    'with one JSON object and nothing else, in this exact shape:\n'
    '{"recognised": true, "works": ["...", "..."], "shared_name": false, '
    '"note": "..."}\n\n'
    '"recognised" is true only if you can name real, published books by '
    'exactly this author. "works" lists up to five of them, real titles '
    'only, none invented; an empty list when you know none. '
    '"shared_name" is true if more than one published writer has this '
    'name. "note" is one sentence on who this author is, or "unknown".\n\n'
    'Author: {author}\n'
    'Book in hand: {title}')

# The brief asks for what sets the author apart, series by series, and
# says what it means in the target language. Asked for "the author's
# manner in general, not this book", every model wrote the same brief
# for every writer of historical mysteries ("clear prose, functional
# dialogue"), and one hedged each point ("it varies", "no reliable
# information on this") instead of leaving it out. What keeps the brief
# on the right book is the excerpt the pipeline appends (see
# ``book_excerpt``): from the names and the period in it every model
# tested told which of the author's series the book belongs to, where
# from the title alone they placed it in another series or credited it
# to another writer's detective. The title is never evidence enough.
#
# The brief says how the forms of address of the target language fit
# the book, and not which form each pair uses: that is settled chapter
# by chapter, as the pairs meet (see DEFAULT_NOVEL_ADDRESS_PROMPT), by
# a request that reads the brief.
DEFAULT_NOVEL_AUTHOR_STYLE_PROMPT = (
    'You are preparing a brief for the translator of "{title}" by '
    '{author}, from <slang> into <tlang>. The translator works on the '
    'book a few pages at a time. What they lack is what a reader who '
    'knows this writer brings to it: how the prose sounds across the '
    'book and the series, and which choices keep it sounding that way '
    'in <tlang>. Answer from what you know; do not search anything.\n\n'
    'Start from the most specific thing you know for certain. If you '
    'can tell which of the author\'s series this book belongs to, '
    'describe the manner of that series: who narrates and from how '
    'close, the voice of the protagonist, how the recurring characters '
    'speak and differ from one another. An author with several series '
    'often writes each one differently, and the series is what the '
    'translator needs. If you cannot tell, describe the author\'s manner '
    'across the work you know: not knowing this particular book is no '
    'reason to decline. Never work out a series, a period or a '
    'protagonist from the title alone.\n\n'
    'Be specific. What would fit any writer of the genre is of no use '
    'to the translator: "clear prose", "functional dialogue", "a brisk '
    'pace", "period vocabulary". Name what sets this author apart: the '
    'narrator\'s habits, the shape of the sentences in description and '
    'in action, the tone of the humour and whom it targets, the '
    'recurring oaths, titles, forms of address and period or foreign '
    'terms, the mannerisms of the main characters, and what a '
    'translation would most easily flatten. Then say what that means in '
    '<tlang>: the register of the narration, how the forms of address '
    'of <tlang> fit the kinds of characters the book has and the '
    'relationships between its recurring characters, how titles, oaths and period words are best carried '
    'over, and what must not be modernised, smoothed or made more '
    'literary. Leave the names of people and places as they are: the '
    'glossary settles them.\n\n'
    'Do not recount the plot or reveal how anything ends, do not review '
    'or praise, and do not explain how you know what you say. Leave out '
    'whatever you cannot state with confidence, and leave it out '
    'silently: never write that something is unknown, that it varies, '
    'or that no reliable information exists.\n\n'
    'Only if you know nothing reliable about how this author writes, or '
    'the name belongs to several writers and you cannot tell which one '
    'wrote this book, reply with exactly: %s\n\n'
    'Write 200 to 350 words of plain prose in <tlang>. Reply with the '
    'brief itself and nothing else: no preamble, no headings, no lists, '
    'no citations, no closing remarks.\n\n'
    'Author: {author}\n'
    'Known works of this author, for orientation: {works}\n'
    'Book: {title}\n'
    'Original language: <slang>\n'
    'Translation language: <tlang>\n\n'
    '{excerpt}') % NO_AUTHOR_INFORMATION

# What the excerpt appended to the brief request is for. Without the
# last sentence models wrote about "the opening pages" and "the passage
# from the middle" instead of about the book.
AUTHOR_EXCERPT_INTRO = (
    'Excerpts from this book follow: its opening pages, which may be '
    'front matter, a historical note or a prologue in another voice, '
    'and a stretch from the middle. Use them to recognise the book or '
    'its series from the names, the period and the setting they show, '
    'and to check what you remember against the prose itself: where '
    'the two disagree, the excerpts win. Quote a few words of them when '
    'that makes a point, but write about the book and not about the '
    'excerpts: do not summarise them or refer to them.')
