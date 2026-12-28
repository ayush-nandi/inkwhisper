import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { BrandMark } from './BrandMark'
import {
  IconArrowRight,
  IconBookOpen,
  IconHeadphones,
  IconMessage,
  IconPlay,
} from './Icons'
import './LandingPage.css'

type CompanionTab = 'recap' | 'audio' | 'chat'

const SAMPLE_WAVEFORM = [
  24, 42, 68, 50, 82, 62, 38, 76, 92, 54, 46, 80, 64, 34, 58, 86, 48, 36, 70,
  52, 28, 60, 44, 32,
]

export function LandingPage() {
  const [scrolled, setScrolled] = useState(false)
  const [activeTab, setActiveTab] = useState<CompanionTab>('recap')

  useEffect(() => {
    const onScroll = () => setScrolled(window.scrollY > 12)
    onScroll()
    window.addEventListener('scroll', onScroll, { passive: true })
    return () => window.removeEventListener('scroll', onScroll)
  }, [])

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
        {/* Hero */}
        <section className="hero" aria-labelledby="hero-heading">
          <div className="wrap hero-grid">
            <div className="hero-copy">
              <h1 id="hero-heading" className="hero-title">
                Your books,
                <br />
                brought to life.
              </h1>
              <p className="hero-lead">
                A personal EPUB reading companion. Upload your books, resume on
                the exact page you left off, and revisit the story with
                spoiler-aware recaps, audio summaries, and grounded chat.
              </p>
              <div className="hero-actions">
                <Link to="/signup" className="btn btn--primary btn--lg">
                  Start your library
                  <IconArrowRight size={16} />
                </Link>
                <Link to="/login" className="btn btn--ghost btn--lg">
                  Log in
                </Link>
              </div>
            </div>

            <div
              className="hero-stage-wrap"
              aria-label="Illustrative editorial preview of an open book, reading page, and recap slip"
            >
              <div className="hero-stage">
                {/* Fine archival registration hairline */}
                <div className="stage-rule-top" aria-hidden="true">
                  <span>SPECIMEN</span>
                  <span>EPUB &middot; CH. 04</span>
                </div>

                {/* Specimen cloth book cover */}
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

                {/* Open reading page */}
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

                {/* Compact spoiler-aware recap & audio card */}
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

        {/* How it works */}
        <section className="how-section" aria-labelledby="how-heading">
          <div className="wrap">
            <div className="section-head">
              <h2 id="how-heading" className="section-title">
                How it works
              </h2>
              <p className="section-note">
                Three quiet steps from file upload to conversation.
              </p>
            </div>

            <ol className="how-grid">
              <li className="how-step">
                <span className="how-index" aria-hidden="true">
                  01
                </span>
                <h3 className="how-step-title">Upload an EPUB</h3>
                <p className="how-step-copy">
                  Add EPUB files from your device to your own library. Cover art
                  and metadata appear automatically when available.
                </p>
              </li>

              <li className="how-step">
                <span className="how-index" aria-hidden="true">
                  02
                </span>
                <h3 className="how-step-title">Read and resume</h3>
                <p className="how-step-copy">
                  Read in a calm paginated layout with adjustable font size and
                  light or dark paper themes. Your exact place is saved as you
                  go.
                </p>
              </li>

              <li className="how-step">
                <span className="how-index" aria-hidden="true">
                  03
                </span>
                <h3 className="how-step-title">
                  Revisit with recaps &amp; chat
                </h3>
                <p className="how-step-copy">
                  Generate spoiler-aware text or audio recaps up to your current
                  page, and ask questions grounded in passages you have already
                  read.
                </p>
              </li>
            </ol>
          </div>
        </section>

        {/* Companion preview */}
        <section
          className="companion-section"
          aria-labelledby="companion-heading"
        >
          <div className="wrap companion-grid">
            <div className="companion-copy">
              <h2 id="companion-heading" className="section-title">
                A reading companion that respects your place.
              </h2>
              <p className="companion-lead">
                Every recap and answer is anchored to the progress you have
                saved &mdash; nothing from later chapters leaks ahead.
              </p>

              <div
                className="companion-tabs"
                role="tablist"
                aria-label="Preview companion features"
              >
                <button
                  type="button"
                  role="tab"
                  aria-selected={activeTab === 'recap'}
                  className={`companion-tab ${activeTab === 'recap' ? 'is-active' : ''}`}
                  onClick={() => setActiveTab('recap')}
                >
                  <IconBookOpen size={17} />
                  <span>Recap so far</span>
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={activeTab === 'audio'}
                  className={`companion-tab ${activeTab === 'audio' ? 'is-active' : ''}`}
                  onClick={() => setActiveTab('audio')}
                >
                  <IconHeadphones size={17} />
                  <span>Audio recap</span>
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={activeTab === 'chat'}
                  className={`companion-tab ${activeTab === 'chat' ? 'is-active' : ''}`}
                  onClick={() => setActiveTab('chat')}
                >
                  <IconMessage size={17} />
                  <span>Book chat</span>
                </button>
              </div>
            </div>

            <div className="companion-panel-wrap">
              <div className="companion-panel" role="tabpanel">
                <div className="companion-panel-head">
                  <span className="companion-panel-title">
                    {activeTab === 'recap' && 'Recap so far'}
                    {activeTab === 'audio' && 'Voice recap'}
                    {activeTab === 'chat' && 'Book chat'}
                  </span>
                  <span className="companion-panel-meta">
                    Sample preview &middot; 42%
                  </span>
                </div>

                {activeTab === 'recap' && (
                  <div className="companion-panel-body">
                    <p>
                      Through Chapter 4, Hannah has settled back into the harbor
                      house to sort her father&rsquo;s papers. The town is
                      preparing for winter ferry closures while a missing ledger
                      entry raises questions about the last October crossing.
                    </p>
                    <p className="companion-panel-foot">
                      When you finish a book, a full-book recap with major
                      events, characters, themes, and the ending becomes
                      available too.
                    </p>
                  </div>
                )}

                {activeTab === 'audio' && (
                  <div className="companion-panel-body">
                    <p>
                      Turn either your current spoiler-safe recap or your
                      completed full-book recap into spoken audio and play it
                      directly inside the reader drawer.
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

                {activeTab === 'chat' && (
                  <div className="companion-panel-body companion-chat-body">
                    <div className="sample-msg sample-msg--user">
                      What did Hannah find in the study?
                    </div>
                    <div className="sample-msg sample-msg--assistant">
                      <p>
                        She found her father&rsquo;s ferry ledger stored beneath
                        the brass lamp, with entries stopping abruptly after the
                        final October crossing.
                      </p>
                      <div className="sample-source">
                        Source: Chapter 4 &middot; &ldquo;The brass lamp&rdquo;
                      </div>
                    </div>
                  </div>
                )}
              </div>
            </div>
          </div>
        </section>

        {/* Quiet final CTA */}
        <section className="cta-section" aria-labelledby="cta-heading">
          <div className="wrap cta-inner">
            <h2 id="cta-heading" className="cta-title">
              Ready to open your next book?
            </h2>
            <div className="cta-actions">
              <Link to="/signup" className="btn btn--primary btn--lg">
                Create your library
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
              Personal EPUB reading companion with saved progress, recaps, and
              book chat.
            </p>
          </div>
          <div className="landing-footer-links">
            <Link to="/login">Log in</Link>
            <Link to="/signup">Create account</Link>
          </div>
        </div>
      </footer>
    </div>
  )
}
