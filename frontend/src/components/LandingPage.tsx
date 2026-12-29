import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { FALLBACK_SUPPORTED_LANGUAGES } from '../services/books'
import { BrandMark } from './BrandMark'
import {
  IconArrowRight,
  IconBookmark,
  IconBookOpen,
  IconHeadphones,
  IconList,
  IconMessage,
  IconMic,
  IconMoon,
  IconPlay,
  IconSun,
} from './Icons'
import './LandingPage.css'

type CompanionTab = 'chat' | 'voice' | 'recap' | 'audio' | 'full'
type PodcastPreviewAct = 0 | 1

const SAMPLE_WAVEFORM = [
  24, 42, 68, 50, 82, 62, 38, 76, 92, 54, 46, 80, 64, 34, 58, 86, 48, 36, 70,
  52, 28, 60, 44, 32,
]

const PODCAST_ACTS: Array<{
  title: string
  time: string
  turns: Array<{
    role: 'host_a' | 'host_b'
    name: string
    label: string
    offset: string
    text: string
  }>
}> = [
  {
    title: 'The unfinished ledger',
    time: '0:00',
    turns: [
      {
        role: 'host_a',
        name: 'Shubh',
        label: 'The Analyst',
        offset: '0:00',
        text: 'What struck me most about the closing chapters is how the missing October entry stops being a mystery and becomes a portrait of silence.',
      },
      {
        role: 'host_b',
        name: 'Aditi',
        label: 'The Curious Reader',
        offset: '0:42',
        text: 'Wait — do you really think Hannah forgave him for leaving it blank, or did she simply decide the harbor needed a different record?',
      },
    ],
  },
  {
    title: 'Memory and the final crossing',
    time: '4:18',
    turns: [
      {
        role: 'host_b',
        name: 'Aditi',
        label: 'The Curious Reader',
        offset: '4:18',
        text: 'When she writes that last line under the brass lamp, it echoes chapter four — except now she is the one keeping watch.',
      },
      {
        role: 'host_a',
        name: 'Shubh',
        label: 'The Analyst',
        offset: '5:04',
        text: 'Exactly. That symmetry turns the brass lamp into the book’s quiet anchor: preservation is an act of care, not certainty.',
      },
    ],
  },
]

const PODCAST_FORMATS = [
  { name: 'Short', range: '5–8 min', detail: 'Two focused acts' },
  { name: 'Medium', range: '10–15 min', detail: 'Three-act deep dive' },
  { name: 'Long', range: '20–30 min', detail: 'Five-act full analysis' },
]

export function LandingPage() {
  const [scrolled, setScrolled] = useState(false)
  const [activeTab, setActiveTab] = useState<CompanionTab>('chat')
  const [previewTheme, setPreviewTheme] = useState<'paper' | 'night'>('paper')
  const [podcastAct, setPodcastAct] = useState<PodcastPreviewAct>(0)
  const [activeTurnIdx, setActiveTurnIdx] = useState<number>(0)

  useEffect(() => {
    const onScroll = () => setScrolled(window.scrollY > 12)
    onScroll()
    window.addEventListener('scroll', onScroll, { passive: true })
    return () => window.removeEventListener('scroll', onScroll)
  }, [])

  const currentAct = PODCAST_ACTS[podcastAct]

  return (
    <div className="landing">
      <a href="#landing-main" className="skip-link">
        Skip to content
      </a>

      <header className={`landing-header ${scrolled ? 'is-scrolled' : ''}`}>
        <div className="wrap landing-header-inner">
          <Link to="/" className="brand-lockup" aria-label="InkWhisper home">
            <BrandMark size={26} />
            <span>InkWhisper</span>
          </Link>

          <nav className="landing-section-links" aria-label="Page sections">
            <a href="#features">Features</a>
            <a href="#podcast-studio">Podcast Studio</a>
            <a href="#languages">Languages</a>
          </nav>

          <nav className="landing-nav" aria-label="Account navigation">
            <Link to="/login" className="btn btn--ghost btn--sm">
              Log in
            </Link>
            <Link to="/signup" className="btn btn--primary btn--sm">
              Get started
            </Link>
          </nav>
        </div>
      </header>

      <main id="landing-main">
        {/* 1. Hero */}
        <section className="hero" aria-labelledby="hero-heading">
          <div className="wrap hero-grid">
            <div className="hero-copy">
              <h1 id="hero-heading" className="hero-title">
                Your books deserve more than just reading.
              </h1>
              <p className="hero-lead">
                Read EPUB and PDF books in one place &mdash; talk through
                stories hands-free, revisit with recaps, and listen to your
                books with an intelligent reading companion.
              </p>
              <div className="hero-actions">
                <Link to="/signup" className="btn btn--primary btn--lg">
                  Start Reading
                  <IconArrowRight size={16} />
                </Link>
                <a href="#features" className="btn btn--ghost btn--lg">
                  Explore Features
                </a>
              </div>
            </div>

            <div
              className="hero-stage-wrap"
              aria-label="Illustrative editorial preview of an open book, reading page, and recap slip"
            >
              <div className="hero-stage">
                <div className="stage-rule-top" aria-hidden="true">
                  <span>SPECIMEN</span>
                  <span>EPUB &amp; PDF &middot; CH. 04</span>
                </div>

                <div className="specimen-book" aria-hidden="true">
                  <div className="specimen-book-inner">
                    <span className="specimen-book-mark">
                      <span className="specimen-sun" />
                      <span className="specimen-horizon" />
                    </span>
                    <div className="specimen-book-titles">
                      <span className="specimen-book-title">
                        The Harbor
                        <br />
                        Almanac
                      </span>
                      <span className="specimen-book-author">
                        Clara Bennett
                      </span>
                    </div>
                  </div>
                </div>

                <div className="specimen-page" aria-hidden="true">
                  <span className="specimen-ribbon" />
                  <div className="specimen-page-head">
                    <span>Chapter Four</span>
                    <span>p. 118</span>
                  </div>
                  <p className="specimen-prose">
                    By late October the ferries ran only twice a week, leaving
                    the wharf quiet enough to hear the buoys shifting with the
                    tide. Hannah kept the ledger beneath the brass lamp and
                    marked the page where her father&rsquo;s handwriting stopped.
                  </p>
                  <p className="specimen-prose specimen-prose-fade">
                    &ldquo;Every crossing leaves a second record,&rdquo; she
                    wrote in the margin before closing the cover.
                  </p>
                  <div className="specimen-progress">
                    <div className="archival-progress-track">
                      <div
                        className="archival-progress-fill"
                        style={{ width: '42%' }}
                      />
                    </div>
                    <span className="archival-progress-value">42%</span>
                  </div>
                </div>

                <div className="specimen-slip" aria-hidden="true">
                  <div className="specimen-slip-top">
                    <span className="specimen-slip-label">Recap so far</span>
                    <span className="specimen-slip-meta">No spoilers</span>
                  </div>
                  <p className="specimen-slip-copy">
                    Hannah returns to the harbor house and finds her
                    father&rsquo;s incomplete ferry log ending just before winter.
                  </p>
                  <div className="specimen-audio-row">
                    <span className="specimen-play-btn">
                      <IconPlay size={11} />
                    </span>
                    <div className="specimen-wave">
                      {SAMPLE_WAVEFORM.slice(0, 18).map((h, i) => (
                        <span
                          key={i}
                          style={{ height: `${Math.round(h * 0.22)}px` }}
                          className={i < 7 ? 'is-played' : ''}
                        />
                      ))}
                    </div>
                    <span className="specimen-audio-time">Audio</span>
                  </div>
                </div>
              </div>
              <p className="hero-stage-caption">
                Illustrative preview &mdash; separate from your personal library.
              </p>
            </div>
          </div>
        </section>

        {/* 2. Reading experience */}
        <section
          id="features"
          className="reading-section"
          aria-labelledby="reading-heading"
        >
          <div className="wrap reading-grid">
            <div className="reading-copy">
              <h2 id="reading-heading" className="section-title">
                Read EPUB and PDF books in one place.
              </h2>
              <p className="section-note reading-lead">
                Keep both formats in one private library. Reflow EPUB chapters
                or read PDFs in their original page layout &mdash; and pick up
                right where you stopped.
              </p>

              <ul className="reading-features">
                <li>
                  <IconBookOpen size={17} />
                  <div>
                    <strong>Personal EPUB &amp; PDF library</strong>
                    <span>
                      Upload EPUB or PDF files from your device with metadata,
                      cover art when available, and instant search.
                    </span>
                  </div>
                </li>
                <li>
                  <IconList size={17} />
                  <div>
                    <strong>Native PDF reading</strong>
                    <span>
                      Original PDF page layout is preserved with PDF.js &mdash;
                      never converted to EPUB &mdash; with page navigation,
                      zoom, and fit-to-width.
                    </span>
                  </div>
                </li>
                <li>
                  <IconBookmark size={17} />
                  <div>
                    <strong>Saved reading progress</strong>
                    <span>
                      Your exact EPUB position or PDF page persists across
                      refreshes and sessions so you always resume right in
                      place.
                    </span>
                  </div>
                </li>
                <li>
                  <IconSun size={17} />
                  <div>
                    <strong>Paper and Night themes</strong>
                    <span>
                      Read in warm ivory paper or deep charcoal night mode.
                      EPUBs reflow cleanly with adjustable text size; PDFs keep
                      their original page colors.
                    </span>
                  </div>
                </li>
              </ul>
            </div>

            <div className="reader-preview-wrap">
              <div
                className={`reader-specimen ${previewTheme === 'night' ? 'is-night' : ''}`}
              >
                <div className="reader-specimen-bar">
                  <span className="reader-specimen-title">
                    The Harbor Almanac
                  </span>
                  <div
                    className="reader-specimen-toggle"
                    role="group"
                    aria-label="Preview reader theme"
                  >
                    <button
                      type="button"
                      className={previewTheme === 'paper' ? 'is-active' : ''}
                      onClick={() => setPreviewTheme('paper')}
                      aria-pressed={previewTheme === 'paper'}
                    >
                      <IconSun size={13} />
                      <span>Paper</span>
                    </button>
                    <button
                      type="button"
                      className={previewTheme === 'night' ? 'is-active' : ''}
                      onClick={() => setPreviewTheme('night')}
                      aria-pressed={previewTheme === 'night'}
                    >
                      <IconMoon size={13} />
                      <span>Night</span>
                    </button>
                  </div>
                </div>

                <div className="reader-specimen-body">
                  <div className="reader-specimen-toc" aria-hidden="true">
                    <span className="reader-specimen-toc-head">Contents</span>
                    <span>I. The Wharf</span>
                    <span>II. Salt &amp; Ledger</span>
                    <span>III. Winter Notice</span>
                    <span className="is-current">IV. The Brass Lamp</span>
                  </div>
                  <div className="reader-specimen-page">
                    <p className="reader-specimen-kicker">Chapter Four</p>
                    <p>
                      Hannah carried the lantern across the floorboards and
                      opened the ledger flat. Every crossing from April to late
                      October sat neatly beside the tide tables &mdash; until
                      the blank page at the end.
                    </p>
                    <div className="reader-specimen-foot">
                      <span>Chapter 4 &middot; The Brass Lamp</span>
                      <span>42%</span>
                    </div>
                  </div>
                </div>
              </div>
              <p className="hero-stage-caption">
                Try toggling Paper and Night themes above.
              </p>
            </div>
          </div>

          <div className="wrap">
            <div
              className="format-comparison"
              aria-label="Comparison of EPUB and PDF reading modes"
            >
              <div className="format-col">
                <span className="format-col-tag">EPUB</span>
                <h3 className="format-col-title">Reflowable reading</h3>
                <ul className="format-col-list">
                  <li>Adjustable text size and comfortable line measure</li>
                  <li>Paper and Night themes applied across chapter text</li>
                  <li>Nested table of contents and saved reading location</li>
                </ul>
              </div>

              <div className="format-col">
                <span className="format-col-tag">PDF</span>
                <h3 className="format-col-title">Original page layout</h3>
                <ul className="format-col-list">
                  <li>Native PDF.js rendering &mdash; not converted to EPUB</li>
                  <li>Page navigation, jump-to-page, zoom, and fit-to-width</li>
                  <li>Saved last-read page with original document colors</li>
                </ul>
              </div>

              <p className="format-shared-note">
                Both formats connect to the same Book Companion, text and voice
                recaps, and Podcast Studio. PDF AI features work with
                extractable text (OCR for scanned or image-only PDFs is not
                supported yet).
              </p>
            </div>
          </div>
        </section>

        {/* 3 & 4. AI Book Companion & Intelligent Recaps */}
        <section
          id="companion"
          className="companion-section"
          aria-labelledby="companion-heading"
        >
          <div className="wrap companion-grid">
            <div className="companion-copy">
              <h2 id="companion-heading" className="section-title">
                A companion that remembers your place and keeps secrets.
              </h2>
              <p className="companion-lead">
                Ask about characters, relationships, and themes &mdash; or
                generate spoiler-aware text and voice recaps anchored strictly
                to the pages you have read. Works across EPUBs and supported
                text-based PDFs (extractable text required).
              </p>

              <div
                className="companion-tabs"
                role="tablist"
                aria-label="Preview companion and recap features"
              >
                <button
                  type="button"
                  role="tab"
                  aria-selected={activeTab === 'chat'}
                  className={`companion-tab ${activeTab === 'chat' ? 'is-active' : ''}`}
                  onClick={() => setActiveTab('chat')}
                >
                  <IconMessage size={17} />
                  <span>Book chat &amp; passage help</span>
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={activeTab === 'voice'}
                  className={`companion-tab ${activeTab === 'voice' ? 'is-active' : ''}`}
                  onClick={() => setActiveTab('voice')}
                >
                  <IconMic size={17} />
                  <span>Live voice conversation</span>
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={activeTab === 'recap'}
                  className={`companion-tab ${activeTab === 'recap' ? 'is-active' : ''}`}
                  onClick={() => setActiveTab('recap')}
                >
                  <IconBookmark size={17} />
                  <span>Spoiler-aware text recaps</span>
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={activeTab === 'audio'}
                  className={`companion-tab ${activeTab === 'audio' ? 'is-active' : ''}`}
                  onClick={() => setActiveTab('audio')}
                >
                  <IconHeadphones size={17} />
                  <span>Voice recaps</span>
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={activeTab === 'full'}
                  className={`companion-tab ${activeTab === 'full' ? 'is-active' : ''}`}
                  onClick={() => setActiveTab('full')}
                >
                  <IconBookOpen size={17} />
                  <span>Full-book recaps after completion</span>
                </button>
              </div>
            </div>

            <div className="companion-panel-wrap">
              <div className="companion-panel" role="tabpanel">
                <div className="companion-panel-head">
                  <span className="companion-panel-title">
                    {activeTab === 'chat' && 'Book Companion'}
                    {activeTab === 'voice' && 'Live voice conversation'}
                    {activeTab === 'recap' && 'Recap so far'}
                    {activeTab === 'audio' && 'Voice recap'}
                    {activeTab === 'full' && 'Full-book recap'}
                  </span>
                  <span className="companion-panel-meta">
                    {activeTab === 'full'
                      ? 'Sample preview · Completed'
                      : activeTab === 'voice'
                        ? 'Hands-free · Spoiler-safe'
                        : 'Sample preview · 42%'}
                  </span>
                </div>

                {activeTab === 'voice' && (
                  <div className="companion-panel-body companion-voice-body">
                    <div className="sample-voice-status" aria-hidden="true">
                      <span className="sample-voice-dot" />
                      <span>Listening &mdash; speak naturally, interrupt anytime</span>
                    </div>
                    <div className="sample-voice-turns">
                      <div className="sample-msg sample-msg--user">
                        &ldquo;What do we actually know about the missing
                        October page so far?&rdquo;
                      </div>
                      <div className="sample-msg sample-msg--assistant">
                        <p>
                          Only that the ledger ends abruptly just before winter,
                          and Hannah keeps it under the brass lamp while sorting
                          the harbor house papers. I won&rsquo;t look past
                          Chapter 4.
                        </p>
                        <div className="sample-source">
                          Spoken reply &middot; Real-time conversation via
                          LiveKit &amp; Sarvam AI
                        </div>
                      </div>
                    </div>
                    <p className="companion-panel-foot">
                      Not voice-note transcription &mdash; have a live, two-way
                      spoken conversation saved right alongside your text chat.
                    </p>
                  </div>
                )}

                {activeTab === 'chat' && (
                  <div className="companion-panel-body companion-chat-body">
                    <div className="sample-msg sample-msg--user">
                      Why did Hannah keep her father&rsquo;s ferry ledger hidden
                      under the lamp?
                    </div>
                    <div className="sample-msg sample-msg--assistant">
                      <p>
                        Up through Chapter 4, she leaves it beneath the lamp
                        while sorting the harbor house papers, noting that the
                        final October crossing stops abruptly without an
                        explanation.
                      </p>
                      <div className="sample-source">
                        Grounded in Chapter 4 &middot; Select any passage to
                        explain, translate, or clarify
                      </div>
                    </div>
                  </div>
                )}

                {activeTab === 'recap' && (
                  <div className="companion-panel-body">
                    <p>
                      Through Chapter 4, Hannah has returned to the harbor house
                      to sort her father&rsquo;s papers as winter approaches.
                      The town prepares for reduced ferry crossings while a
                      missing October entry lingers in the back of her mind.
                    </p>
                    <p className="companion-panel-foot">
                      Resume a book after weeks away without losing the thread
                      or reading ahead by accident.
                    </p>
                  </div>
                )}

                {activeTab === 'audio' && (
                  <div className="companion-panel-body">
                    <p>
                      Generate spoken audio for either your spoiler-safe recap
                      so far or a completed full-book recap, played inside a
                      custom waveform player right beside the page.
                    </p>
                    <div className="companion-audio-card" aria-hidden="true">
                      <span className="specimen-play-btn specimen-play-btn--lg">
                        <IconPlay size={13} />
                      </span>
                      <div className="specimen-wave specimen-wave--lg">
                        {SAMPLE_WAVEFORM.map((h, i) => (
                          <span
                            key={i}
                            style={{ height: `${Math.round(h * 0.34)}px` }}
                            className={i < 9 ? 'is-played' : ''}
                          />
                        ))}
                      </div>
                      <span className="specimen-audio-time">Voice</span>
                    </div>
                  </div>
                )}

                {activeTab === 'full' && (
                  <div className="companion-panel-body">
                    <p>
                      Once you finish a book, unlock a structured full-book
                      recap covering the overview, major events, character
                      development, central themes, and ending &mdash; saved
                      inside the same Book Companion conversation.
                    </p>
                    <div className="sample-recap-tags" aria-hidden="true">
                      <span>Overview</span>
                      <span>Major events</span>
                      <span>Characters</span>
                      <span>Themes</span>
                      <span>Ending</span>
                    </div>
                  </div>
                )}
              </div>
            </div>
          </div>

          <div className="wrap">
            <div className="voice-callout" aria-labelledby="live-voice-heading">
              <div className="voice-callout-main">
                <div className="voice-callout-icon" aria-hidden="true">
                  <IconMic size={18} />
                </div>
                <div>
                  <h3 id="live-voice-heading" className="voice-callout-title">
                    Your Book. Your Voice. Your Conversation.
                  </h3>
                  <p className="voice-callout-copy">
                    Step into hands-free conversations with your AI book
                    companion. Ask questions, explore characters and discuss
                    ideas naturally through real-time voice interaction &mdash;
                    receiving spoken replies instead of typing or uploading
                    voice notes.
                  </p>
                </div>
              </div>
              <ul className="voice-callout-points">
                <li>Real-time two-way speech via LiveKit &amp; Sarvam AI</li>
                <li>Uses your exact reading progress &amp; spoiler protection</li>
                <li>Turns stay synced with your Book Companion history</li>
              </ul>
            </div>
          </div>
        </section>

        {/* 5. AI Podcast Studio — flagship highlight */}
        <section
          id="podcast-studio"
          className="podcast-section"
          aria-labelledby="podcast-heading"
        >
          <div className="wrap podcast-grid">
            <div className="podcast-copy">
              <p className="podcast-eyebrow">
                <IconHeadphones size={14} />
                <span>Podcast Studio</span>
              </p>
              <h2 id="podcast-heading" className="podcast-title">
                Turn a finished book into a two-host podcast.
              </h2>
              <p className="podcast-lead">
                When you reach 100% completion, InkWhisper unlocks Podcast
                Studio &mdash; transforming the entire book into a thoughtful
                conversation between <strong>The Analyst</strong> and{' '}
                <strong>The Curious Reader</strong> in any of 11 Indian
                languages, with native host voice pairs.
              </p>

              <div className="podcast-formats" aria-label="Episode formats">
                {PODCAST_FORMATS.map((fmt) => (
                  <div key={fmt.name} className="podcast-format-item">
                    <div className="podcast-format-top">
                      <strong>{fmt.name}</strong>
                      <span>{fmt.range}</span>
                    </div>
                    <p>{fmt.detail}</p>
                  </div>
                ))}
              </div>

              <ul className="podcast-bullets">
                <li>
                  Synchronized transcript with distinct host voices and
                  click-to-jump navigation
                </li>
                <li>
                  Custom audio player with 0.75&times;&ndash;2&times; speed,
                  &plusmn;15s seeking, and act jumping
                </li>
                <li>
                  Saved episode history so you can replay anytime without
                  regenerating audio
                </li>
              </ul>

              <p className="podcast-unlock-note">
                Podcast Studio unlocks automatically after you finish an EPUB or
                text-based PDF (100% reading progress), so hosts can discuss
                every twist and the ending freely.
              </p>
            </div>

            <div className="podcast-stage">
              <div className="podcast-specimen">
                <div className="podcast-specimen-head">
                  <div>
                    <span className="podcast-specimen-meta">
                      Sample episode &middot; Medium &middot; English
                    </span>
                    <h3>After the Last Crossing</h3>
                  </div>
                  <div
                    className="podcast-act-switch"
                    role="group"
                    aria-label="Preview podcast acts"
                  >
                    {PODCAST_ACTS.map((act, idx) => (
                      <button
                        key={act.title}
                        type="button"
                        className={podcastAct === idx ? 'is-active' : ''}
                        onClick={() => {
                          setPodcastAct(idx as PodcastPreviewAct)
                          setActiveTurnIdx(0)
                        }}
                        aria-pressed={podcastAct === idx}
                      >
                        Act {idx + 1}
                      </button>
                    ))}
                  </div>
                </div>

                <div className="podcast-specimen-player" aria-hidden="true">
                  <span className="podcast-play-circle">
                    <IconPlay size={14} />
                  </span>
                  <div className="podcast-player-meta">
                    <div className="podcast-player-bar">
                      <span
                        className="podcast-player-fill"
                        style={{ width: podcastAct === 0 ? '34%' : '68%' }}
                      />
                    </div>
                    <div className="podcast-player-times">
                      <span>{currentAct.time}</span>
                      <span>1× &middot; Act {podcastAct + 1}: {currentAct.title}</span>
                      <span>12:40</span>
                    </div>
                  </div>
                </div>

                <div className="podcast-specimen-transcript">
                  {currentAct.turns.map((turn, idx) => {
                    const isActive = idx === activeTurnIdx
                    return (
                      <button
                        key={`${podcastAct}-${idx}`}
                        type="button"
                        className={`podcast-turn podcast-turn-${turn.role} ${isActive ? 'is-active' : ''}`}
                        onClick={() => setActiveTurnIdx(idx)}
                      >
                        <div className="podcast-turn-head">
                          <span className="podcast-turn-name">
                            <span
                              className={`podcast-dot podcast-dot-${turn.role}`}
                              aria-hidden="true"
                            />
                            {turn.name}
                            <span className="podcast-turn-role">
                              {turn.label}
                            </span>
                          </span>
                          <span className="podcast-turn-time">
                            {turn.offset}
                          </span>
                        </div>
                        <p>{turn.text}</p>
                      </button>
                    )
                  })}
                </div>
              </div>
              <p className="podcast-stage-caption">
                Illustrative preview &mdash; actual episodes use your finished
                book and chosen language.
              </p>
            </div>
          </div>
        </section>

        {/* 6. Multilingual experience */}
        <section
          id="languages"
          className="languages-section"
          aria-labelledby="languages-heading"
        >
          <div className="wrap languages-grid">
            <div className="languages-copy">
              <h2 id="languages-heading" className="section-title">
                Read in one language. Discuss in another.
              </h2>
              <p className="companion-lead">
                InkWhisper detects a book&rsquo;s language without ever altering
                the original EPUB or PDF. Choose your preferred language
                independently for chat, passage explanations and translations,
                recaps, voice recaps, and two-host podcasts. Live voice
                availability depends on supported realtime speech voices.
              </p>
            </div>

            <ul
              className="languages-index"
              aria-label="Eleven supported languages"
            >
              {FALLBACK_SUPPORTED_LANGUAGES.map((lang) => (
                <li key={lang.code} className="language-entry">
                  <span className="language-native">{lang.native_name}</span>
                  {lang.native_name !== lang.english_name && (
                    <span className="language-english">{lang.english_name}</span>
                  )}
                </li>
              ))}
            </ul>
          </div>
        </section>

        {/* 7. How it works */}
        <section className="how-section" aria-labelledby="how-heading">
          <div className="wrap">
            <div className="section-head">
              <h2 id="how-heading" className="section-title">
                How it works
              </h2>
              <p className="section-note">
                Three calm steps from uploading a book to revisiting the whole
                story.
              </p>
            </div>

            <ol className="how-grid">
              <li className="how-step">
                <span className="how-index" aria-hidden="true">
                  01
                </span>
                <h3 className="how-step-title">Upload a book</h3>
                <p className="how-step-copy">
                  Add EPUB or PDF files to your personal library. Metadata,
                  covers when available, and language detection are handled
                  automatically.
                </p>
              </li>

              <li className="how-step">
                <span className="how-index" aria-hidden="true">
                  02
                </span>
                <h3 className="how-step-title">Read and resume</h3>
                <p className="how-step-copy">
                  Read reflowable EPUBs with Paper and Night themes or
                  native-layout PDFs with page navigation, zoom, and saved
                  progress.
                </p>
              </li>

              <li className="how-step">
                <span className="how-index" aria-hidden="true">
                  03
                </span>
                <h3 className="how-step-title">
                  Discuss, recap, and listen
                </h3>
                <p className="how-step-copy">
                  Chat or talk hands-free in Live Voice, play spoiler-safe text
                  or voice recaps, and unlock full-book recaps and Podcast
                  Studio when you finish.
                </p>
              </li>
            </ol>
          </div>
        </section>

        {/* 8. Final CTA */}
        <section className="cta-section" aria-labelledby="cta-heading">
          <div className="wrap cta-inner">
            <div>
              <h2 id="cta-heading" className="cta-title">
                Ready to begin your next chapter?
              </h2>
              <p className="cta-note">
                Create an account to build your personal library and start
                reading with InkWhisper.
              </p>
            </div>
            <div className="cta-actions">
              <Link to="/signup" className="btn btn--primary btn--lg">
                Start Reading
                <IconArrowRight size={16} />
              </Link>
              <Link to="/login" className="btn btn--outline btn--lg">
                Log in
              </Link>
            </div>
          </div>
        </section>
      </main>

      <footer className="landing-footer">
        <div className="wrap landing-footer-inner">
          <div className="landing-footer-brand">
            <Link to="/" className="brand-lockup">
              <BrandMark size={20} />
              <span>InkWhisper</span>
            </Link>
            <p className="landing-footer-note">
              Personal EPUB and PDF reading companion with saved progress, live
              voice conversations, recaps, book chat, and two-host audio
              podcasts.
            </p>
          </div>
          <div className="landing-footer-links">
            <a href="#features">Features</a>
            <a href="#podcast-studio">Podcast Studio</a>
            <a href="#languages">Languages</a>
            <Link to="/login">Log in</Link>
            <Link to="/signup">Create account</Link>
          </div>
        </div>
      </footer>
    </div>
  )
}
