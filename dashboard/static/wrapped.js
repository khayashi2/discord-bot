/**
 * Interactive 2026 Wrapped Slideshow (Server-Wide + Personal Member Wrapped).
 *
 * Fetches full-year JSON from /api/wrapped/{year} or
 * /api/wrapped/{year}/member/{id}, builds dynamic story slides, and supports
 * click/keyboard/swipe navigation, autoplay, animated counters, inline Chart.js
 * graphs, "All Cards" mode, and copyable Discord text recaps.
 */

const CUSTOM_EMOJI_RE = /^<(a?):([a-zA-Z0-9_]+):([0-9]+)>$/;
const AUTOPLAY_MS = 7000;

let state = {
    scope: "server",
    year: 2026,
    memberId: "",
    viewMode: "slideshow",
    data: null,
    slides: [],
    currentIndex: 0,
    autoplay: false,
    autoplayTimer: null,
    activeCharts: [],
    loadToken: 0,
    memberSelect: null,
};

function esc(value) {
    return String(value ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
}

function fmtNum(n) {
    return Number(n || 0).toLocaleString();
}

function renderEmoji(raw) {
    const str = String(raw || "");
    const match = CUSTOM_EMOJI_RE.exec(str);
    if (match) {
        const animated = match[1] === "a";
        const name = esc(match[2]);
        const id = match[3];
        const ext = animated ? "gif" : "webp";
        return `<img class="custom-emoji" src="https://cdn.discordapp.com/emojis/${id}.${ext}?size=48" alt=":${name}:" title=":${name}:">`;
    }
    return esc(str);
}

function renderAvatar(url, name, cls = "mini-avatar") {
    const initial = esc((name || "?").trim().charAt(0).toUpperCase() || "?");
    if (url && /^https:\/\/cdn\.discordapp\.com\//.test(url)) {
        return `<img class="${cls}" src="${esc(url)}" alt="${esc(name)}" loading="lazy">`;
    }
    return `<span class="${cls}" aria-hidden="true">${initial}</span>`;
}

function renderDelta(delta, prevYear) {
    if (delta === null || delta === undefined) return "";
    const up = delta >= 0;
    const sign = up ? "+" : "";
    const cls = up ? "delta-up" : "delta-down";
    return `<span class="delta-pill ${cls}">${sign}${delta}% vs ${prevYear}</span>`;
}

function destroyCharts() {
    for (const chart of state.activeCharts) {
        try {
            chart.destroy();
        } catch (_) {
            /* ignore cleanup errors */
        }
    }
    state.activeCharts = [];
}

function animateCounters(root) {
    const nodes = root.querySelectorAll("[data-count-to]");
    nodes.forEach((el) => {
        const target = Number(el.dataset.countTo || 0);
        if (!Number.isFinite(target) || target <= 0) {
            el.textContent = fmtNum(target);
            return;
        }
        const duration = 650;
        const startTime = performance.now();
        const step = (now) => {
            const progress = Math.min(1, (now - startTime) / duration);
            const eased = 1 - Math.pow(1 - progress, 3);
            el.textContent = Math.round(target * eased).toLocaleString();
            if (progress < 1) {
                requestAnimationFrame(step);
            } else {
                el.textContent = target.toLocaleString();
            }
        };
        requestAnimationFrame(step);
    });
}

function renderMonthlyChart(canvas, monthly, highlightMonth) {
    if (!canvas || typeof Chart === "undefined") return;
    const chart = new Chart(canvas, {
        type: "bar",
        data: {
            labels: monthly.map((m) => m.label),
            datasets: [
                {
                    data: monthly.map((m) => m.count),
                    backgroundColor: monthly.map((m) =>
                        highlightMonth && m.month === highlightMonth.month
                            ? "#fde047"
                            : "rgba(255, 255, 255, 0.55)"
                    ),
                    borderRadius: 6,
                },
            ],
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: { legend: { display: false } },
            scales: {
                x: {
                    grid: { display: false },
                    ticks: { color: "rgba(255,255,255,0.85)", font: { size: 11 } },
                },
                y: {
                    beginAtZero: true,
                    grid: { color: "rgba(255,255,255,0.12)" },
                    ticks: { color: "rgba(255,255,255,0.72)", maxTicksLimit: 4 },
                },
            },
        },
    });
    state.activeCharts.push(chart);
}

function renderHourlyChart(canvas, hourly, peakHour) {
    if (!canvas || typeof Chart === "undefined") return;
    const chart = new Chart(canvas, {
        type: "bar",
        data: {
            labels: hourly.map((h) => (h.hour % 3 === 0 ? h.label : "")),
            datasets: [
                {
                    data: hourly.map((h) => h.count),
                    backgroundColor: hourly.map((h) =>
                        peakHour && h.hour === peakHour.hour
                            ? "#38bdf8"
                            : "rgba(255, 255, 255, 0.45)"
                    ),
                    borderRadius: 4,
                },
            ],
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: {
                legend: { display: false },
                tooltip: {
                    callbacks: {
                        title: (items) => {
                            const idx = items[0]?.dataIndex ?? 0;
                            return hourly[idx]?.label || "";
                        },
                    },
                },
            },
            scales: {
                x: {
                    grid: { display: false },
                    ticks: { color: "rgba(255,255,255,0.8)", font: { size: 10 }, autoSkip: false },
                },
                y: {
                    beginAtZero: true,
                    grid: { color: "rgba(255,255,255,0.12)" },
                    ticks: { color: "rgba(255,255,255,0.7)", maxTicksLimit: 4 },
                },
            },
        },
    });
    state.activeCharts.push(chart);
}

function buildServerDiscordSummary(data) {
    const ov = data.overview;
    const topCh = data.channels.top_channels[0];
    const topUser = data.people.top_chatters[0];
    const topWord = data.language.top_words[0];
    const topRx = data.language.top_reaction_emoji[0] || data.language.top_emoji[0];
    const lines = [
        `✨ **Server ${data.year} Wrapped** — *${data.persona.emoji} ${data.persona.title}*`,
        `• **Messages:** ${fmtNum(ov.total_messages)} across ${fmtNum(ov.active_days)} active days (${ov.longest_streak_days}-day streak)`,
        `• **Active Members:** ${fmtNum(ov.active_members)} | **Words Typed:** ${fmtNum(ov.total_words)}`,
    ];
    if (topUser) lines.push(`• **#1 Chatter:** ${topUser.display_name} (${fmtNum(topUser.count)} msgs)`);
    if (topCh) lines.push(`• **Top Channel:** #${topCh.name} (${topCh.share_pct}%)`);
    if (data.rhythm.busiest_day) {
        lines.push(`• **Busiest Day:** ${data.rhythm.busiest_day.label} (${fmtNum(data.rhythm.busiest_day.count)} msgs)`);
    }
    if (topWord) lines.push(`• **Word of the Year:** "${topWord.word}" (${fmtNum(topWord.count)}x)`);
    if (topRx) lines.push(`• **Top Emoji:** ${topRx.emoji} (${fmtNum(topRx.count)}x)`);
    if (ov.total_reactions > 0) lines.push(`• **Total Reactions:** ${fmtNum(ov.total_reactions)}`);
    return lines.join("\n");
}

function buildMemberDiscordSummary(data) {
    const m = data.member;
    const ov = data.overview;
    const topCh = data.channels.top_channels[0];
    const topWord = data.language.top_words[0];
    const soulmate = data.inner_circle.soulmate;
    const lines = [
        `🎁 **${m.display_name}'s ${data.year} Discord Wrapped** — *${data.persona.emoji} ${data.persona.title}*`,
        `• **Messages:** ${fmtNum(ov.total_messages)}${ov.rank ? ` (Rank #${ov.rank} · Top ${ov.percentile}%)` : ""}`,
        `• **Active Days:** ${fmtNum(ov.active_days)} | **Best Streak:** ${ov.longest_streak_days} days`,
    ];
    if (topCh) lines.push(`• **Home Channel:** #${topCh.name} (${topCh.share_pct}%)`);
    if (data.rhythm.peak_hour) lines.push(`• **Peak Hour:** ${data.rhythm.peak_hour.label} PT`);
    if (topWord) lines.push(`• **Signature Word:** "${topWord.word}" (${fmtNum(topWord.count)}x)`);
    if (soulmate) lines.push(`• **Chat Soulmate:** ${soulmate.display_name} (${fmtNum(soulmate.count)} interactions)`);
    if (data.hall_of_fame.total_reactions_received > 0) {
        lines.push(`• **Reactions Received:** ${fmtNum(data.hall_of_fame.total_reactions_received)}`);
    }
    return lines.join("\n");
}

/* ---- Server Wrapped Slides ---- */

function buildServerSlides(data) {
    const ov = data.overview;
    const yr = data.year;
    const slides = [];

    // 1. Cover
    slides.push({
        id: "cover",
        theme: "theme-intro",
        html: `
            <div class="cover-center">
                <span class="slide-kicker">Server Edition</span>
                <div class="cover-year">${yr}</div>
                <h2 class="slide-title">Your Server, Unwrapped</h2>
                <p class="slide-subtitle">
                    ${ov.total_messages > 0
                        ? `${fmtNum(ov.total_messages)} messages, ${fmtNum(ov.active_members)} voices, and a full year of unforgettable chaos.`
                        : `No human messages have been recorded for ${yr} yet. Run the backfill script to populate ${yr}!`}
                </p>
                ${ov.total_messages > 0 ? `
                    <div class="badge-row" style="margin-bottom: 1.2rem;">
                        <span class="achievement-badge">${esc(data.persona.emoji)} ${esc(data.persona.title)}</span>
                        ${ov.total_reactions > 0 ? `<span class="achievement-badge">🔥 ${fmtNum(ov.total_reactions)} Reactions</span>` : ""}
                        ${ov.longest_streak_days > 1 ? `<span class="achievement-badge">⚡ ${ov.longest_streak_days}-Day Streak</span>` : ""}
                    </div>
                ` : ""}
            </div>
        `,
    });

    if (ov.total_messages === 0) {
        return slides;
    }

    // 2. Year in Numbers
    slides.push({
        id: "numbers",
        theme: "theme-numbers",
        html: `
            <span class="slide-kicker">By The Numbers</span>
            <h2 class="slide-title">You had a lot to say in ${yr}.</h2>
            <div>
                <span class="hero-stat-number" data-count-to="${ov.total_messages}">0</span>
                ${renderDelta(ov.yoy_delta_pct, yr - 1)}
            </div>
            <p class="slide-subtitle" style="margin-top:0.35rem;">
                total messages sent — averaging <strong>${fmtNum(ov.avg_messages_per_day)}</strong> per active day.
            </p>
            <div class="metric-grid">
                <div class="glass-tile">
                    <div class="tile-val" data-count-to="${ov.total_words}">0</div>
                    <div class="tile-label">Words Typed</div>
                </div>
                <div class="glass-tile">
                    <div class="tile-val" data-count-to="${ov.active_members}">0</div>
                    <div class="tile-label">Active Members</div>
                    ${ov.newcomers_count > 0 ? `<div class="tile-sub">+${ov.newcomers_count} joined in ${yr}</div>` : ""}
                </div>
                <div class="glass-tile">
                    <div class="tile-val">${ov.longest_streak_days}d</div>
                    <div class="tile-label">Longest Daily Streak</div>
                    ${ov.longest_streak_start ? `<div class="tile-sub">${esc(ov.longest_streak_start)} → ${esc(ov.longest_streak_end)}</div>` : ""}
                </div>
                <div class="glass-tile">
                    <div class="tile-val" data-count-to="${ov.total_attachments}">0</div>
                    <div class="tile-label">Attachments Shared</div>
                    ${ov.total_links > 0 ? `<div class="tile-sub">${fmtNum(ov.total_links)} links dropped</div>` : ""}
                </div>
            </div>
        `,
    });

    // 3. Rhythm of the Year
    const rh = data.rhythm;
    slides.push({
        id: "rhythm",
        theme: "theme-rhythm",
        html: `
            <span class="slide-kicker">The Rhythm of ${yr}</span>
            <h2 class="slide-title">
                ${rh.busiest_month ? `${esc(rh.busiest_month.label)} was peak energy.` : `How ${yr} unfolded.`}
            </h2>
            <div class="slide-chart-box">
                <canvas data-chart="monthly"></canvas>
            </div>
            <div class="metric-grid">
                ${rh.busiest_day ? `
                    <div class="glass-tile">
                        <div class="tile-val">${esc(rh.busiest_day.label)}</div>
                        <div class="tile-label">The Day the Server Broke</div>
                        <div class="tile-sub">${fmtNum(rh.busiest_day.count)} msgs${rh.busiest_day.top_channel ? ` · #${esc(rh.busiest_day.top_channel)}` : ""}</div>
                    </div>
                ` : ""}
                ${rh.peak_hour ? `
                    <div class="glass-tile">
                        <div class="tile-val">${esc(rh.peak_hour.label)} PT</div>
                        <div class="tile-label">Peak Hour</div>
                        <div class="tile-sub">${rh.night_owl_pct}% sent between 12–5 AM</div>
                    </div>
                ` : ""}
                ${rh.peak_day_of_week ? `
                    <div class="glass-tile">
                        <div class="tile-val">${esc(rh.peak_day_of_week.day)}</div>
                        <div class="tile-label">Loudest Day of Week</div>
                        <div class="tile-sub">${fmtNum(rh.peak_day_of_week.count)} messages</div>
                    </div>
                ` : ""}
            </div>
        `,
        onMount(container) {
            renderMonthlyChart(
                container.querySelector('[data-chart="monthly"]'),
                rh.monthly_activity,
                rh.busiest_month
            );
        },
    });

    // 4. Channels & Threads
    const ch = data.channels;
    if (ch.top_channels.length > 0) {
        const maxCh = ch.top_channels[0].count || 1;
        slides.push({
            id: "channels",
            theme: "theme-channels",
            html: `
                <span class="slide-kicker">Where It All Happened</span>
                <h2 class="slide-title">#${esc(ch.top_channels[0].name)} owned ${yr}.</h2>
                <p class="slide-subtitle">
                    Capturing <strong>${ch.top_channels[0].share_pct}%</strong> of all messages across ${ov.active_channels} active channels.
                </p>
                <div class="bar-list">
                    ${ch.top_channels.map((c, idx) => `
                        <div class="bar-row">
                            <div class="bar-row-head">
                                <span>#${idx + 1} &nbsp; #${esc(c.name)}</span>
                                <span class="bar-row-meta">${fmtNum(c.count)} (${c.share_pct}%)</span>
                            </div>
                            <div class="bar-track">
                                <div class="bar-fill" style="width:${Math.max(6, Math.round((c.count / maxCh) * 100))}%"></div>
                            </div>
                        </div>
                    `).join("")}
                </div>
                ${ch.top_threads.length > 0 ? `
                    <div style="margin-top:0.9rem;">
                        <div class="sub-heading">Top Threads & Forum Posts</div>
                        <div class="pill-cloud">
                            ${ch.top_threads.map((t) => `
                                <span class="word-pill">🧵 ${esc(t.name)} <span class="pill-count">${fmtNum(t.count)}</span></span>
                            `).join("")}
                        </div>
                    </div>
                ` : ""}
            `,
        });
    }

    // 5. Main Characters (Top Chatters)
    const chatters = data.people.top_chatters;
    if (chatters.length > 0) {
        const maxUser = chatters[0].count || 1;
        slides.push({
            id: "people",
            theme: "theme-people",
            html: `
                <span class="slide-kicker">The Main Characters</span>
                <h2 class="slide-title">${esc(chatters[0].display_name)} carried the chat.</h2>
                <p class="slide-subtitle">Click any member to jump straight into their Personal ${yr} Wrapped.</p>
                <div class="bar-list">
                    ${chatters.slice(0, 5).map((u, idx) => `
                        <div class="bar-row">
                            <div class="bar-row-head">
                                <span class="member-chip">
                                    <span>#${idx + 1}</span>
                                    ${renderAvatar(u.avatar_url, u.display_name)}
                                    <span>${esc(u.display_name)}${u.departed ? " (Left)" : ""}</span>
                                    <button type="button" class="jump-member-btn" data-jump-member="${esc(u.id)}">Unwrap →</button>
                                </span>
                                <span class="bar-row-meta">${fmtNum(u.count)} (${u.share_pct}%)</span>
                            </div>
                            <div class="bar-track">
                                <div class="bar-fill" style="width:${Math.max(8, Math.round((u.count / maxUser) * 100))}%"></div>
                            </div>
                        </div>
                    `).join("")}
                </div>
            `,
        });
    }

    // 6. Language, Emoji, Catchphrases & Brainrot
    const lang = data.language;
    slides.push({
        id: "language",
        theme: "theme-language",
        html: `
            <span class="slide-kicker">The Language of ${yr}</span>
            <h2 class="slide-title">
                ${lang.top_words[0] ? `"${esc(lang.top_words[0].word)}" defined the vocabulary.` : `How the server spoke.`}
            </h2>
            <div class="split-two">
                <div class="glass-tile">
                    <div class="sub-heading">Top Words</div>
                    <div class="pill-cloud">
                        ${lang.top_words.length
                            ? lang.top_words.slice(0, 8).map((w) => `<span class="word-pill">${esc(w.word)} <span class="pill-count">${fmtNum(w.count)}</span></span>`).join("")
                            : `<span class="tile-sub">Not enough words yet</span>`}
                    </div>
                </div>
                <div class="glass-tile">
                    <div class="sub-heading">${lang.top_reaction_emoji.length ? "Top Reaction Emoji" : "Top Message Emoji"}</div>
                    <div class="pill-cloud">
                        ${(lang.top_reaction_emoji.length ? lang.top_reaction_emoji : lang.top_emoji).slice(0, 8).map((e) => `
                            <span class="word-pill">${renderEmoji(e.emoji)} <span class="pill-count">${fmtNum(e.count)}</span></span>
                        `).join("") || `<span class="tile-sub">No emoji data</span>`}
                    </div>
                </div>
            </div>
            ${lang.top_catchphrases.length ? `
                <div class="glass-tile" style="margin-top:0.8rem;">
                    <div class="sub-heading">Signature ${yr} Catchphrases</div>
                    <div class="pill-cloud">
                        ${lang.top_catchphrases.slice(0, 5).map((p) => `
                            <span class="word-pill">“${esc(p.phrase)}” <span class="pill-count">${fmtNum(p.total_uses)}x</span></span>
                        `).join("")}
                    </div>
                </div>
            ` : ""}
            <div class="metric-grid" style="margin-top:0.8rem;">
                ${lang.brainrot_champion ? `
                    <div class="glass-tile">
                        <div class="tile-val">🧠 ${esc(lang.brainrot_champion.display_name)}</div>
                        <div class="tile-label">Brainrot Champion (${fmtNum(lang.brainrot_champion.count)} hits)</div>
                        ${lang.top_brainrot_terms[0] ? `<div class="tile-sub">Top term: “${esc(lang.top_brainrot_terms[0].term)}”</div>` : ""}
                    </div>
                ` : ""}
                ${lang.profanity_champion ? `
                    <div class="glass-tile">
                        <div class="tile-val">🤬 ${esc(lang.profanity_champion.display_name)}</div>
                        <div class="tile-label">Sailor Mouth (${fmtNum(lang.profanity_champion.count)} swears)</div>
                        <div class="tile-sub">${fmtNum(lang.profanity_total_hits)} total across server</div>
                    </div>
                ` : ""}
            </div>
        `,
    });

    // 7. Hall of Fame (Enriched Reactions + Links + Longest)
    const hof = data.hall_of_fame;
    slides.push({
        id: "hof",
        theme: "theme-hof",
        html: `
            <span class="slide-kicker">Hall of Fame</span>
            <h2 class="slide-title">
                ${hof.most_reacted_messages.length ? `The biggest bangers of ${yr}.` : `Notable moments & top links.`}
            </h2>
            ${hof.most_reacted_messages.length ? `
                <div class="quote-stack">
                    ${hof.most_reacted_messages.map((msg, idx) => `
                        <div class="quote-card">
                            <div class="quote-head">
                                <span class="member-chip">
                                    ${renderAvatar(msg.author_avatar, msg.author_name)}
                                    <strong>#${idx + 1} ${esc(msg.author_name)}</strong>
                                    <span>in #${esc(msg.channel_name)}</span>
                                </span>
                                <span>${esc(msg.date)} · ${fmtNum(msg.reaction_count)} reactions</span>
                            </div>
                            <div class="quote-body">${esc(msg.content)}</div>
                            <div class="rx-row">
                                ${msg.reactions.map((rx) => `<span class="rx-chip">${renderEmoji(rx.emoji)} ${rx.count}</span>`).join("")}
                            </div>
                        </div>
                    `).join("")}
                </div>
            ` : `
                ${hof.longest_message ? `
                    <div class="quote-card">
                        <div class="quote-head">
                            <strong>📖 Longest Essay (${fmtNum(hof.longest_message.length)} chars) — ${esc(hof.longest_message.author_name)}</strong>
                            <span>#${esc(hof.longest_message.channel_name)} · ${esc(hof.longest_message.date)}</span>
                        </div>
                        <div class="quote-body">${esc(hof.longest_message.snippet)}</div>
                    </div>
                ` : ""}
                <div class="enrich-hint">
                    Tip: Re-run <code>python -m scripts.backfill --year ${yr}</code> to pull Discord reactions, explicit replies, mentions, and threads into the Hall of Fame.
                </div>
            `}
            <div class="metric-grid" style="margin-top:0.85rem;">
                ${hof.funniest_member ? `
                    <div class="glass-tile">
                        <div class="tile-val">😂 ${esc(hof.funniest_member.display_name)}</div>
                        <div class="tile-label">Funniest Member</div>
                        <div class="tile-sub">${fmtNum(hof.funniest_member.count)} laugh reactions received</div>
                    </div>
                ` : ""}
                ${hof.top_domains.length ? `
                    <div class="glass-tile">
                        <div class="sub-heading">Most Shared Links</div>
                        <div class="pill-cloud">
                            ${hof.top_domains.slice(0, 5).map((d) => `<span class="word-pill">${esc(d.domain)} <span class="pill-count">${fmtNum(d.count)}</span></span>`).join("")}
                        </div>
                    </div>
                ` : ""}
            </div>
        `,
    });

    // 8. Connections & Drama (Replies + Mentions)
    const conn = data.connections;
    if (conn.chat_soulmates.length || conn.most_pinged.length) {
        slides.push({
            id: "connections",
            theme: "theme-connections",
            html: `
                <span class="slide-kicker">Connections & Drama</span>
                <h2 class="slide-title">Who couldn't stop talking to whom?</h2>
                <p class="slide-subtitle">
                    ${conn.soulmates_source === "replies"
                        ? "Ranked by direct Discord replies exchanged in " + yr + "."
                        : "Estimated from back-to-back conversations (run enriched backfill for direct reply tracking)."}
                </p>
                ${conn.chat_soulmates.length ? `
                    <div class="bar-list">
                        ${conn.chat_soulmates.slice(0, 4).map((pair, idx) => `
                            <div class="soulmate-pair-row">
                                <span class="soulmate-names">
                                    <span>#${idx + 1}</span>
                                    ${renderAvatar(pair.member_a.avatar_url, pair.member_a.display_name)}
                                    <span>${esc(pair.member_a.display_name)}</span>
                                    <span>⇄</span>
                                    ${renderAvatar(pair.member_b.avatar_url, pair.member_b.display_name)}
                                    <span>${esc(pair.member_b.display_name)}</span>
                                </span>
                                <span class="bar-row-meta">${fmtNum(pair.count)} ${conn.soulmates_source === "replies" ? "replies" : "exchanges"}</span>
                            </div>
                        `).join("")}
                    </div>
                ` : ""}
                ${conn.most_pinged.length || conn.biggest_pinger ? `
                    <div class="metric-grid" style="margin-top:0.85rem;">
                        ${conn.most_pinged[0] ? `
                            <div class="glass-tile">
                                <div class="tile-val">🔔 ${esc(conn.most_pinged[0].display_name)}</div>
                                <div class="tile-label">Most Pinged Member</div>
                                <div class="tile-sub">Mentioned ${fmtNum(conn.most_pinged[0].count)} times</div>
                            </div>
                        ` : ""}
                        ${conn.biggest_pinger ? `
                            <div class="glass-tile">
                                <div class="tile-val">📢 ${esc(conn.biggest_pinger.display_name)}</div>
                                <div class="tile-label">Biggest Pinger</div>
                                <div class="tile-sub">Sent ${fmtNum(conn.biggest_pinger.count)} mentions</div>
                            </div>
                        ` : ""}
                    </div>
                ` : ""}
            `,
        });
    }

    // 9. Awards & Superlatives
    if (data.awards.length > 0) {
        slides.push({
            id: "awards",
            theme: "theme-awards",
            html: `
                <span class="slide-kicker">${yr} Superlatives</span>
                <h2 class="slide-title">And the trophies go to…</h2>
                <div class="awards-grid">
                    ${data.awards.map((a) => `
                        <div class="award-tile">
                            <span class="award-icon">${esc(a.icon)}</span>
                            <div>
                                <div class="award-title">${esc(a.title)}</div>
                                <div class="award-winner">${esc(a.member_name)}</div>
                                <div class="award-detail">${esc(a.detail)}</div>
                            </div>
                        </div>
                    `).join("")}
                </div>
            `,
        });
    }

    // 10. Server Summary Receipt
    const topCh = ch.top_channels[0];
    const topUser = chatters[0];
    const topWord = lang.top_words[0];
    const topEm = lang.top_reaction_emoji[0] || lang.top_emoji[0];
    slides.push({
        id: "summary",
        theme: "theme-summary",
        html: `
            <span class="slide-kicker">That's A Wrap</span>
            <div class="receipt-card">
                <div class="receipt-head">
                    <div>
                        <div class="slide-title" style="font-size:1.55rem; margin-bottom:0.2rem;">
                            ${esc(data.persona.emoji)} ${esc(data.persona.title)}
                        </div>
                        <div class="tile-label">${esc(data.persona.subtitle)}</div>
                    </div>
                    <div class="cover-year" style="font-size:2.2rem; margin:0;">${yr}</div>
                </div>
                <div class="receipt-grid">
                    <div>
                        <div class="receipt-item-label">Total Messages</div>
                        <div class="receipt-item-val">${fmtNum(ov.total_messages)}</div>
                    </div>
                    <div>
                        <div class="receipt-item-label">#1 Chatter</div>
                        <div class="receipt-item-val">${topUser ? esc(topUser.display_name) : "—"}</div>
                    </div>
                    <div>
                        <div class="receipt-item-label">Top Channel</div>
                        <div class="receipt-item-val">${topCh ? "#" + esc(topCh.name) : "—"}</div>
                    </div>
                    <div>
                        <div class="receipt-item-label">Busiest Day</div>
                        <div class="receipt-item-val">${rh.busiest_day ? esc(rh.busiest_day.label) : "—"}</div>
                    </div>
                    <div>
                        <div class="receipt-item-label">Word of ${yr}</div>
                        <div class="receipt-item-val">${topWord ? `“${esc(topWord.word)}”` : "—"}</div>
                    </div>
                    <div>
                        <div class="receipt-item-label">Top Emoji</div>
                        <div class="receipt-item-val">${topEm ? `${renderEmoji(topEm.emoji)} (${fmtNum(topEm.count)})` : "—"}</div>
                    </div>
                </div>
                <div class="recap-actions">
                    <button type="button" class="wrapped-btn" data-export-png>⬇ Download PNG</button>
                    <button type="button" class="wrapped-btn wrapped-btn-ghost" data-copy-summary="server">📋 Copy Discord Summary</button>
                    <button type="button" class="wrapped-btn wrapped-btn-ghost" data-switch-personal>🎁 View Personal Wrapped</button>
                </div>
            </div>
        `,
    });

    return slides;
}

/* ---- Personal Member Wrapped Slides ---- */

function buildMemberSlides(data) {
    const m = data.member;
    const ov = data.overview;
    const yr = data.year;
    const slides = [];

    // 1. Cover
    slides.push({
        id: "m-cover",
        theme: "theme-intro",
        html: `
            <div class="cover-center">
                <span class="slide-kicker">Personal Wrapped</span>
                <div class="cover-avatar-ring">
                    ${m.avatar_url && /^https:\/\/cdn\.discordapp\.com\//.test(m.avatar_url)
                        ? `<img src="${esc(m.avatar_url)}" alt="${esc(m.display_name)}">`
                        : `<div class="avatar-fallback">${esc((m.display_name || "?").charAt(0).toUpperCase())}</div>`}
                </div>
                <div class="cover-year" style="font-size:clamp(2.4rem, 7vw, 4rem);">${yr}</div>
                <h2 class="slide-title">${esc(m.display_name)}</h2>
                <p class="slide-subtitle">
                    ${ov.total_messages > 0
                        ? `Rank <strong>#${ov.rank}</strong> of ${ov.active_members_total} active members · Top <strong>${ov.percentile}%</strong> of the server.`
                        : `Zero messages recorded in ${yr}. Pure stealth mode.`}
                </p>
                ${m.joined_at ? `<span class="achievement-badge">Joined ${esc(m.joined_at)}${m.departed ? " · Departed" : ""}</span>` : ""}
            </div>
        `,
    });

    // Special 2-slide edition for 0-message lurkers
    if (ov.total_messages === 0) {
        slides.push({
            id: "m-lurker",
            theme: "theme-summary",
            html: `
                <div class="persona-hero">
                    <div class="persona-emoji">${esc(data.persona.emoji)}</div>
                    <div class="persona-title">${esc(data.persona.title)}</div>
                    <div class="persona-sub">${esc(data.persona.subtitle)}</div>
                    <div class="badge-row">
                        ${data.persona.badges.map((b) => `<span class="achievement-badge">${esc(b)}</span>`).join("")}
                    </div>
                </div>
            `,
        });
        return slides;
    }

    // 2. Your Year in Numbers + First Message
    slides.push({
        id: "m-numbers",
        theme: "theme-numbers",
        html: `
            <span class="slide-kicker">Your ${yr} Volume</span>
            <h2 class="slide-title">You sent <span data-count-to="${ov.total_messages}">0</span> messages.</h2>
            <p class="slide-subtitle">
                That's <strong>${ov.share_of_server_pct}%</strong> of the entire server
                ${renderDelta(ov.yoy_delta_pct, yr - 1)}
            </p>
            <div class="metric-grid">
                <div class="glass-tile">
                    <div class="tile-val" data-count-to="${ov.total_words}">0</div>
                    <div class="tile-label">Words Typed</div>
                    <div class="tile-sub">Avg ${ov.avg_message_length} chars/msg</div>
                </div>
                <div class="glass-tile">
                    <div class="tile-val">${ov.active_days}</div>
                    <div class="tile-label">Active Days</div>
                </div>
                <div class="glass-tile">
                    <div class="tile-val">${ov.longest_streak_days}d</div>
                    <div class="tile-label">Longest Streak</div>
                    ${ov.longest_streak_start ? `<div class="tile-sub">${esc(ov.longest_streak_start)} → ${esc(ov.longest_streak_end)}</div>` : ""}
                </div>
            </div>
            ${ov.first_message ? `
                <div class="quote-card" style="margin-top:0.9rem;">
                    <div class="quote-head">
                        <strong>🕰️ Your First Message of ${yr}</strong>
                        <span>#${esc(ov.first_message.channel_name)} · ${esc(ov.first_message.date)}</span>
                    </div>
                    <div class="quote-body">${esc(ov.first_message.snippet)}</div>
                </div>
            ` : ""}
        `,
    });

    // 3. Rhythm & Clock
    const rh = data.rhythm;
    slides.push({
        id: "m-rhythm",
        theme: "theme-rhythm",
        html: `
            <span class="slide-kicker">Your Clock & Rhythm</span>
            <h2 class="slide-title">
                ${rh.peak_hour ? `You came alive at ${esc(rh.peak_hour.label)} PT.` : `Your ${yr} pace.`}
            </h2>
            <div class="split-two">
                <div>
                    <div class="sub-heading">By Month</div>
                    <div class="slide-chart-box" style="height:175px;">
                        <canvas data-chart="m-monthly"></canvas>
                    </div>
                </div>
                <div>
                    <div class="sub-heading">By Hour (Pacific)</div>
                    <div class="slide-chart-box" style="height:175px;">
                        <canvas data-chart="m-hourly"></canvas>
                    </div>
                </div>
            </div>
            <div class="metric-grid" style="margin-top:0.5rem;">
                ${rh.busiest_month ? `
                    <div class="glass-tile">
                        <div class="tile-val">${esc(rh.busiest_month.label)}</div>
                        <div class="tile-label">Biggest Month (${fmtNum(rh.busiest_month.count)} msgs)</div>
                    </div>
                ` : ""}
                ${rh.busiest_day ? `
                    <div class="glass-tile">
                        <div class="tile-val">${esc(rh.busiest_day.label)}</div>
                        <div class="tile-label">Biggest Day (${fmtNum(rh.busiest_day.count)} msgs)</div>
                    </div>
                ` : ""}
                <div class="glass-tile">
                    <div class="tile-val">${rh.night_owl_pct}%</div>
                    <div class="tile-label">Late-Night Share (12–5 AM)</div>
                </div>
            </div>
        `,
        onMount(container) {
            renderMonthlyChart(
                container.querySelector('[data-chart="m-monthly"]'),
                rh.monthly_activity,
                rh.busiest_month
            );
            renderHourlyChart(
                container.querySelector('[data-chart="m-hourly"]'),
                rh.hourly_activity,
                rh.peak_hour
            );
        },
    });

    // 4. Home Base Channels
    const ch = data.channels;
    if (ch.top_channels.length > 0) {
        const maxCh = ch.top_channels[0].count || 1;
        slides.push({
            id: "m-channels",
            theme: "theme-channels",
            html: `
                <span class="slide-kicker">Your Home Base</span>
                <h2 class="slide-title">You lived in #${esc(ch.top_channels[0].name)}.</h2>
                <p class="slide-subtitle">
                    <strong>${ch.top_channels[0].share_pct}%</strong> of your ${yr} messages landed there across ${ch.channels_visited} channels visited.
                </p>
                <div class="bar-list">
                    ${ch.top_channels.map((c, idx) => `
                        <div class="bar-row">
                            <div class="bar-row-head">
                                <span>#${idx + 1} &nbsp; ${c.is_thread ? "🧵" : "#"}${esc(c.name)}</span>
                                <span class="bar-row-meta">${fmtNum(c.count)} (${c.share_pct}%)</span>
                            </div>
                            <div class="bar-track">
                                <div class="bar-fill" style="width:${Math.max(8, Math.round((c.count / maxCh) * 100))}%"></div>
                            </div>
                        </div>
                    `).join("")}
                </div>
            `,
        });
    }

    // 5. Vocabulary, Emoji & Vibe
    const lang = data.language;
    slides.push({
        id: "m-language",
        theme: "theme-language",
        html: `
            <span class="slide-kicker">Your Vocabulary</span>
            <h2 class="slide-title">
                ${lang.top_words[0] ? `You couldn't stop saying “${esc(lang.top_words[0].word)}”.` : `Your signature style.`}
            </h2>
            <div class="split-two">
                <div class="glass-tile">
                    <div class="sub-heading">Top Words (${fmtNum(lang.unique_words)} unique)</div>
                    <div class="pill-cloud">
                        ${lang.top_words.map((w) => `<span class="word-pill">${esc(w.word)} <span class="pill-count">${fmtNum(w.count)}</span></span>`).join("") || `<span class="tile-sub">—</span>`}
                    </div>
                </div>
                <div class="glass-tile">
                    <div class="sub-heading">Favorite Emoji</div>
                    <div class="pill-cloud">
                        ${lang.top_emoji.map((e) => `<span class="word-pill">${renderEmoji(e.emoji)} <span class="pill-count">${fmtNum(e.count)}</span></span>`).join("") || `<span class="tile-sub">Emoji minimalist</span>`}
                    </div>
                </div>
            </div>
            <div class="metric-grid" style="margin-top:0.8rem;">
                <div class="glass-tile">
                    <div class="tile-val">${lang.brainrot_hits}</div>
                    <div class="tile-label">Brainrot Hits</div>
                    ${lang.top_brainrot_terms[0] ? `<div class="tile-sub">Top: “${esc(lang.top_brainrot_terms[0].term)}”</div>` : ""}
                </div>
                <div class="glass-tile">
                    <div class="tile-val">${lang.profanity_count}</div>
                    <div class="tile-label">Swears Dropped</div>
                    ${lang.top_profanity_word ? `<div class="tile-sub">Favorite: “${esc(lang.top_profanity_word)}”</div>` : ""}
                </div>
                <div class="glass-tile">
                    <div class="tile-val">${ov.attachments_shared}</div>
                    <div class="tile-label">Attachments</div>
                    ${lang.top_domains[0] ? `<div class="tile-sub">Top link: ${esc(lang.top_domains[0].domain)}</div>` : ""}
                </div>
            </div>
        `,
    });

    // 6. Inner Circle
    const ic = data.inner_circle;
    if (ic.soulmate || ic.most_pinged_by.length || ic.most_pinged.length) {
        slides.push({
            id: "m-circle",
            theme: "theme-connections",
            html: `
                <span class="slide-kicker">Your Inner Circle</span>
                <h2 class="slide-title">
                    ${ic.soulmate ? `${esc(ic.soulmate.display_name)} was your #1 chat soulmate.` : `Your server connections.`}
                </h2>
                ${ic.soulmate ? `
                    <div class="soulmate-hero">
                        ${renderAvatar(m.avatar_url, m.display_name, "med-avatar")}
                        <span style="font-size:1.5rem;">⇄</span>
                        ${renderAvatar(ic.soulmate.avatar_url, ic.soulmate.display_name, "med-avatar")}
                        <div style="text-align:left;">
                            <div style="font-weight:800; color:#fff; font-size:1.1rem;">${esc(ic.soulmate.display_name)}</div>
                            <div class="tile-label">${fmtNum(ic.soulmate.count)} ${ic.source === "replies" ? "direct replies exchanged" : "back-to-back exchanges"}</div>
                        </div>
                    </div>
                ` : ""}
                <div class="split-two">
                    ${ic.top_buddies.length > 1 ? `
                        <div class="glass-tile">
                            <div class="sub-heading">Top Chat Buddies</div>
                            <div class="pill-cloud">
                                ${ic.top_buddies.map((b) => `<span class="word-pill">${esc(b.display_name)} <span class="pill-count">${fmtNum(b.count)}</span></span>`).join("")}
                            </div>
                        </div>
                    ` : ""}
                    ${ic.most_pinged_by.length || ic.most_pinged.length ? `
                        <div class="glass-tile">
                            <div class="sub-heading">Mentions & Pings</div>
                            ${ic.most_pinged_by[0] ? `<div class="tile-label">Most pinged by: <strong>${esc(ic.most_pinged_by[0].display_name)}</strong> (${ic.most_pinged_by[0].count}x)</div>` : ""}
                            ${ic.most_pinged[0] ? `<div class="tile-label" style="margin-top:0.35rem;">You pinged most: <strong>${esc(ic.most_pinged[0].display_name)}</strong> (${ic.most_pinged[0].count}x)</div>` : ""}
                        </div>
                    ` : ""}
                </div>
            `,
        });
    }

    // 7. Personal Hall of Fame
    const hof = data.hall_of_fame;
    if (hof.most_reacted_message || hof.longest_message) {
        slides.push({
            id: "m-hof",
            theme: "theme-hof",
            html: `
                <span class="slide-kicker">Your Hall of Fame</span>
                <h2 class="slide-title">
                    ${hof.total_reactions_received > 0
                        ? `You earned ${fmtNum(hof.total_reactions_received)} reactions.`
                        : `Your standout post of ${yr}.`}
                </h2>
                ${hof.top_reactions_received.length ? `
                    <div class="pill-cloud" style="margin-bottom:0.9rem;">
                        ${hof.top_reactions_received.map((rx) => `<span class="word-pill">${renderEmoji(rx.emoji)} <span class="pill-count">${fmtNum(rx.count)}</span></span>`).join("")}
                    </div>
                ` : ""}
                ${hof.most_reacted_message ? `
                    <div class="quote-card">
                        <div class="quote-head">
                            <strong>🔥 Your Biggest Banger (#${esc(hof.most_reacted_message.channel_name)})</strong>
                            <span>${esc(hof.most_reacted_message.date)} · ${fmtNum(hof.most_reacted_message.reaction_count)} reactions</span>
                        </div>
                        <div class="quote-body">${esc(hof.most_reacted_message.content)}</div>
                        <div class="rx-row">
                            ${hof.most_reacted_message.reactions.map((rx) => `<span class="rx-chip">${renderEmoji(rx.emoji)} ${rx.count}</span>`).join("")}
                        </div>
                    </div>
                ` : ""}
                ${hof.longest_message ? `
                    <div class="quote-card" style="margin-top:0.75rem; border-left-color:#38bdf8;">
                        <div class="quote-head">
                            <strong>📖 Your Longest Essay (${fmtNum(hof.longest_message.length)} chars)</strong>
                            <span>#${esc(hof.longest_message.channel_name)} · ${esc(hof.longest_message.date)}</span>
                        </div>
                        <div class="quote-body">${esc(hof.longest_message.snippet)}</div>
                    </div>
                ` : ""}
            `,
        });
    }

    // 8. Persona & Badges (+ Timeline / Tier List tie-ins)
    const ex = data.extras || {};
    slides.push({
        id: "m-persona",
        theme: "theme-awards",
        html: `
            <span class="slide-kicker">Your ${yr} Persona</span>
            <div class="persona-hero">
                <div class="persona-emoji">${esc(data.persona.emoji)}</div>
                <div class="persona-title">${esc(data.persona.title)}</div>
                <div class="persona-sub">${esc(data.persona.subtitle)}</div>
                ${data.persona.badges.length ? `
                    <div class="badge-row">
                        ${data.persona.badges.map((b) => `<span class="achievement-badge">${esc(b)}</span>`).join("")}
                    </div>
                ` : ""}
            </div>
            ${ex.year_status || (ex.tier_placements && ex.tier_placements.length) ? `
                <div class="split-two">
                    ${ex.year_status ? `
                        <div class="glass-tile">
                            <div class="sub-heading">${yr} Timeline Status</div>
                            <div class="tile-val" style="text-transform:capitalize;">${esc(ex.year_status.status.replace("_", " "))}</div>
                            ${ex.year_status.note ? `<div class="tile-sub">“${esc(ex.year_status.note)}”</div>` : ""}
                        </div>
                    ` : ""}
                    ${ex.tier_placements && ex.tier_placements.length ? `
                        <div class="glass-tile">
                            <div class="sub-heading">Server Tier Lists</div>
                            <div class="pill-cloud">
                                ${ex.tier_placements.map((t) => `<span class="word-pill">${esc(t.list_name)} <span class="pill-count">${esc(t.tier)}-Tier</span></span>`).join("")}
                            </div>
                        </div>
                    ` : ""}
                </div>
            ` : ""}
        `,
    });

    // 9. Personal Summary Receipt
    const topCh = ch.top_channels[0];
    const topWord = lang.top_words[0];
    slides.push({
        id: "m-summary",
        theme: "theme-summary",
        html: `
            <span class="slide-kicker">Your ${yr} Wrapped Card</span>
            <div class="receipt-card">
                <div class="receipt-head">
                    <div class="member-chip">
                        ${renderAvatar(m.avatar_url, m.display_name, "med-avatar")}
                        <div>
                            <div style="font-size:1.25rem; font-weight:900; color:#fff;">${esc(m.display_name)}</div>
                            <div class="tile-label">${esc(data.persona.emoji)} ${esc(data.persona.title)}</div>
                        </div>
                    </div>
                    <div class="cover-year" style="font-size:2rem; margin:0;">${yr}</div>
                </div>
                <div class="receipt-grid">
                    <div>
                        <div class="receipt-item-label">Messages & Rank</div>
                        <div class="receipt-item-val">${fmtNum(ov.total_messages)} (#${ov.rank})</div>
                    </div>
                    <div>
                        <div class="receipt-item-label">Home Channel</div>
                        <div class="receipt-item-val">${topCh ? "#" + esc(topCh.name) : "—"}</div>
                    </div>
                    <div>
                        <div class="receipt-item-label">Peak Hour</div>
                        <div class="receipt-item-val">${rh.peak_hour ? esc(rh.peak_hour.label) + " PT" : "—"}</div>
                    </div>
                    <div>
                        <div class="receipt-item-label">Signature Word</div>
                        <div class="receipt-item-val">${topWord ? `“${esc(topWord.word)}”` : "—"}</div>
                    </div>
                    <div>
                        <div class="receipt-item-label">Chat Soulmate</div>
                        <div class="receipt-item-val">${ic.soulmate ? esc(ic.soulmate.display_name) : "—"}</div>
                    </div>
                    <div>
                        <div class="receipt-item-label">Reactions Earned</div>
                        <div class="receipt-item-val">${fmtNum(hof.total_reactions_received)}</div>
                    </div>
                </div>
                <div class="recap-actions">
                    <button type="button" class="wrapped-btn" data-export-png>⬇ Download PNG</button>
                    <button type="button" class="wrapped-btn wrapped-btn-ghost" data-copy-summary="member">📋 Copy Discord Summary</button>
                    <button type="button" class="wrapped-btn wrapped-btn-ghost" data-copy-link>🔗 Copy Link</button>
                    <button type="button" class="wrapped-btn wrapped-btn-ghost" data-switch-server>🌐 Server Wrapped</button>
                </div>
            </div>
        `,
    });

    return slides;
}

/* ---- Rendering & Navigation ---- */

function stopAutoplay() {
    if (state.autoplayTimer) {
        clearTimeout(state.autoplayTimer);
        state.autoplayTimer = null;
    }
}

function scheduleAutoplay() {
    stopAutoplay();
    if (!state.autoplay || state.viewMode !== "slideshow") return;
    if (state.currentIndex >= state.slides.length - 1) {
        state.autoplay = false;
        updateAutoplayButton();
        return;
    }
    state.autoplayTimer = setTimeout(() => {
        goToSlide(state.currentIndex + 1);
    }, AUTOPLAY_MS);
}

function updateAutoplayButton() {
    const btn = document.getElementById("wrapped-autoplay-btn");
    if (!btn) return;
    btn.textContent = state.autoplay ? "⏸ Pause" : "▶ Auto";
    btn.classList.toggle("active", state.autoplay);
}

function wireSlideActions(container) {
    container.querySelectorAll("[data-jump-member]").forEach((btn) => {
        btn.addEventListener("click", (e) => {
            e.stopPropagation();
            const mid = btn.dataset.jumpMember;
            switchToMember(mid);
        });
    });

    container.querySelectorAll("[data-switch-personal]").forEach((btn) => {
        btn.addEventListener("click", () => setScope("member"));
    });

    container.querySelectorAll("[data-switch-server]").forEach((btn) => {
        btn.addEventListener("click", () => setScope("server"));
    });

    container.querySelectorAll("[data-export-png]").forEach((btn) => {
        btn.addEventListener("click", () => exportWrappedPng(btn));
    });

    container.querySelectorAll("[data-copy-summary]").forEach((btn) => {
        btn.addEventListener("click", async () => {
            const text =
                state.scope === "server"
                    ? buildServerDiscordSummary(state.data)
                    : buildMemberDiscordSummary(state.data);
            try {
                await navigator.clipboard.writeText(text);
                const orig = btn.textContent;
                btn.textContent = "✓ Copied!";
                setTimeout(() => {
                    btn.textContent = orig;
                }, 1800);
            } catch (_) {
                window.prompt("Copy your Wrapped summary:", text);
            }
        });
    });

    container.querySelectorAll("[data-copy-link]").forEach((btn) => {
        btn.addEventListener("click", async () => {
            try {
                await navigator.clipboard.writeText(window.location.href);
                const orig = btn.textContent;
                btn.textContent = "✓ Link Copied!";
                setTimeout(() => {
                    btn.textContent = orig;
                }, 1800);
            } catch (_) {
                window.prompt("Copy link:", window.location.href);
            }
        });
    });
}

function renderProgressBar() {
    const bar = document.getElementById("wrapped-progress");
    bar.innerHTML = state.slides
        .map((_, idx) => {
            const cls =
                idx < state.currentIndex
                    ? "done"
                    : idx === state.currentIndex
                      ? state.autoplay
                          ? "active autoplaying"
                          : "active"
                      : "";
            return `<button type="button" class="progress-seg ${cls}" data-slide-idx="${idx}" aria-label="Go to slide ${idx + 1}"><span class="progress-seg-fill"></span></button>`;
        })
        .join("");

    bar.querySelectorAll(".progress-seg").forEach((seg) => {
        seg.addEventListener("click", () => {
            goToSlide(Number(seg.dataset.slideIdx));
        });
    });
}

function goToSlide(index) {
    if (!state.slides.length) return;
    stopAutoplay();
    destroyCharts();

    const clamped = Math.max(0, Math.min(state.slides.length - 1, index));
    state.currentIndex = clamped;
    const slide = state.slides[clamped];

    const stage = document.getElementById("wrapped-stage");
    stage.className = `wrapped-stage ${slide.theme}`;

    const viewport = document.getElementById("wrapped-slide-viewport");
    viewport.innerHTML = `<div class="slide-content">${slide.html}</div>`;

    document.getElementById("wrapped-slide-counter").textContent =
        `${clamped + 1} / ${state.slides.length}`;
    document.getElementById("wrapped-prev-btn").disabled = clamped === 0;
    const nextBtn = document.getElementById("wrapped-next-btn");
    nextBtn.disabled = clamped === state.slides.length - 1;
    nextBtn.textContent = clamped === state.slides.length - 1 ? "Done ✓" : "Next →";

    renderProgressBar();
    animateCounters(viewport);
    wireSlideActions(viewport);
    if (typeof slide.onMount === "function") {
        slide.onMount(viewport);
    }
    scheduleAutoplay();
}

function renderAllCardsGrid() {
    stopAutoplay();
    destroyCharts();
    const grid = document.getElementById("wrapped-grid");
    grid.innerHTML = "";
    state.slides.forEach((slide) => {
        const card = document.createElement("div");
        card.className = `grid-slide-card ${slide.theme}`;
        card.innerHTML = slide.html;
        grid.appendChild(card);
        animateCounters(card);
        wireSlideActions(card);
        if (typeof slide.onMount === "function") {
            slide.onMount(card);
        }
    });
}

function syncUrl() {
    const url = new URL(window.location.href);
    url.searchParams.set("year", String(state.year));
    if (state.scope === "member" && state.memberId) {
        url.searchParams.set("member_id", state.memberId);
    } else {
        url.searchParams.delete("member_id");
    }
    window.history.replaceState({}, "", url.toString());
}

function showPanel(panelId) {
    for (const id of [
        "wrapped-loading",
        "wrapped-error",
        "wrapped-pick-member",
        "wrapped-stage-wrap",
        "wrapped-grid",
    ]) {
        const el = document.getElementById(id);
        if (el) el.hidden = id !== panelId;
    }
}

function setExportStatus(message) {
    const box = document.getElementById("wrapped-export-status");
    if (!box) return;
    if (!message) {
        box.hidden = true;
        box.textContent = "";
    } else {
        box.textContent = message;
        box.hidden = false;
    }
}

function updateExportButton() {
    const btn = document.getElementById("wrapped-export-png-btn");
    if (!btn) return;
    const ready = Boolean(state.data) && (state.scope === "server" || Boolean(state.memberId));
    btn.disabled = !ready || state.exportBusy;
}

function filenameFromDisposition(header, fallback) {
    if (!header) return fallback;
    const utf8Match = /filename\*=UTF-8''([^;]+)/i.exec(header);
    if (utf8Match) {
        try {
            return decodeURIComponent(utf8Match[1]);
        } catch (_) {
            /* fall through */
        }
    }
    const plainMatch = /filename="([^"]+)"/i.exec(header);
    return plainMatch ? plainMatch[1] : fallback;
}

async function exportWrappedPng(triggerBtn) {
    if (state.exportBusy || !state.data) return;
    if (state.scope === "member" && !state.memberId) return;

    const toolbarBtn = document.getElementById("wrapped-export-png-btn");
    const activeBtn = triggerBtn || toolbarBtn;
    const origText = activeBtn ? activeBtn.textContent : "";

    state.exportBusy = true;
    setExportStatus("");
    updateExportButton();
    if (activeBtn) {
        activeBtn.disabled = true;
        activeBtn.textContent = "Rendering PNG…";
    }

    const url =
        state.scope === "server"
            ? `/wrapped/${state.year}/export.png`
            : `/wrapped/${state.year}/member/${encodeURIComponent(state.memberId)}/export.png`;
    const fallbackName =
        state.scope === "server"
            ? `Server Wrapped - ${state.year}.png`
            : `Wrapped - ${state.year}.png`;

    try {
        const resp = await fetch(url);
        if (!resp.ok) {
            let detail = `HTTP ${resp.status}`;
            try {
                const body = await resp.json();
                if (typeof body.detail === "string") detail = body.detail;
            } catch (_) {
                /* non-JSON error */
            }
            throw new Error(detail);
        }
        const blob = await resp.blob();
        const filename = filenameFromDisposition(
            resp.headers.get("content-disposition"),
            fallbackName
        );
        const link = document.createElement("a");
        link.href = URL.createObjectURL(blob);
        link.download = filename;
        document.body.appendChild(link);
        link.click();
        link.remove();
        setTimeout(() => URL.revokeObjectURL(link.href), 10000);
    } catch (err) {
        setExportStatus(`Couldn't export PNG: ${err.message}`);
    } finally {
        state.exportBusy = false;
        if (activeBtn) {
            activeBtn.textContent = origText;
            activeBtn.disabled = false;
        }
        updateExportButton();
    }
}

function renderCurrentView() {
    updateExportButton();
    if (!state.data) return;
    if (state.viewMode === "grid") {
        showPanel("wrapped-grid");
        renderAllCardsGrid();
    } else {
        showPanel("wrapped-stage-wrap");
        goToSlide(state.currentIndex);
    }
}

async function loadWrapped() {
    stopAutoplay();
    destroyCharts();
    setExportStatus("");
    syncUrl();

    if (state.scope === "member" && !state.memberId) {
        state.data = null;
        state.slides = [];
        updateExportButton();
        showPanel("wrapped-pick-member");
        return;
    }

    const token = ++state.loadToken;
    state.data = null;
    updateExportButton();
    showPanel("wrapped-loading");

    const endpoint =
        state.scope === "server"
            ? `/api/wrapped/${state.year}`
            : `/api/wrapped/${state.year}/member/${encodeURIComponent(state.memberId)}`;

    try {
        const resp = await fetch(endpoint);
        if (token !== state.loadToken) return;
        if (!resp.ok) {
            throw new Error(`HTTP ${resp.status}`);
        }
        const data = await resp.json();
        if (token !== state.loadToken) return;

        state.data = data;
        state.slides =
            state.scope === "server"
                ? buildServerSlides(data)
                : buildMemberSlides(data);
        state.currentIndex = 0;
        renderCurrentView();
    } catch (err) {
        if (token !== state.loadToken) return;
        document.getElementById("wrapped-error-text").textContent =
            `Couldn't load ${state.year} Wrapped (${err.message}).`;
        showPanel("wrapped-error");
    }
}

function setScope(newScope) {
    state.scope = newScope;
    document.querySelectorAll(".scope-tab").forEach((btn) => {
        const active = btn.dataset.scope === newScope;
        btn.classList.toggle("active", active);
        btn.setAttribute("aria-selected", String(active));
    });
    document
        .getElementById("member-picker-wrap")
        .classList.toggle("visible", newScope === "member");
    loadWrapped();
}

function switchToMember(memberId) {
    state.memberId = String(memberId || "");
    if (state.memberSelect) {
        state.memberSelect.setValue(state.memberId, true);
    } else {
        const sel = document.getElementById("wrapped-member-select");
        if (sel) sel.value = state.memberId;
    }
    setScope("member");
}

function initWrapped() {
    const app = document.getElementById("wrapped-app");
    if (!app) return;

    state.year = Number(app.dataset.selectedYear) || 2026;
    state.memberId = app.dataset.initialMemberId || "";

    // Initialize Tom Select on member picker if available
    const memberSelectEl = document.getElementById("wrapped-member-select");
    if (memberSelectEl && typeof TomSelect !== "undefined") {
        state.memberSelect = new TomSelect(memberSelectEl, {
            allowEmptyOption: true,
            placeholder: "Pick a member...",
            onChange(value) {
                state.memberId = value || "";
                if (state.scope !== "member" && state.memberId) {
                    setScope("member");
                } else {
                    loadWrapped();
                }
            },
        });
    } else if (memberSelectEl) {
        memberSelectEl.addEventListener("change", () => {
            state.memberId = memberSelectEl.value || "";
            loadWrapped();
        });
    }

    // Scope tabs
    document.querySelectorAll(".scope-tab").forEach((btn) => {
        btn.addEventListener("click", () => setScope(btn.dataset.scope));
    });

    // Year select
    document
        .getElementById("wrapped-year-select")
        .addEventListener("change", (e) => {
            state.year = Number(e.target.value) || 2026;
            loadWrapped();
        });

    // View mode tabs
    document.querySelectorAll(".view-tab").forEach((btn) => {
        btn.addEventListener("click", () => {
            state.viewMode = btn.dataset.view;
            document.querySelectorAll(".view-tab").forEach((b) => {
                b.classList.toggle("active", b.dataset.view === state.viewMode);
            });
            renderCurrentView();
        });
    });

    // Prev / Next / Autoplay / Replay / Retry / Export PNG
    const exportToolbarBtn = document.getElementById("wrapped-export-png-btn");
    if (exportToolbarBtn) {
        exportToolbarBtn.addEventListener("click", () => exportWrappedPng(exportToolbarBtn));
    }
    document
        .getElementById("wrapped-prev-btn")
        .addEventListener("click", () => goToSlide(state.currentIndex - 1));
    document
        .getElementById("wrapped-next-btn")
        .addEventListener("click", () => goToSlide(state.currentIndex + 1));
    document
        .getElementById("wrapped-replay-btn")
        .addEventListener("click", () => goToSlide(0));
    document
        .getElementById("wrapped-retry-btn")
        .addEventListener("click", () => loadWrapped());
    document
        .getElementById("wrapped-autoplay-btn")
        .addEventListener("click", () => {
            state.autoplay = !state.autoplay;
            updateAutoplayButton();
            renderProgressBar();
            if (state.autoplay) {
                if (state.currentIndex >= state.slides.length - 1) {
                    goToSlide(0);
                } else {
                    scheduleAutoplay();
                }
            } else {
                stopAutoplay();
            }
        });

    // Keyboard navigation
    document.addEventListener("keydown", (e) => {
        if (state.viewMode !== "slideshow" || !state.slides.length) return;
        const tag = (e.target && e.target.tagName) || "";
        if (tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA") return;

        if (e.key === "ArrowRight" || e.key === " ") {
            e.preventDefault();
            goToSlide(state.currentIndex + 1);
        } else if (e.key === "ArrowLeft") {
            e.preventDefault();
            goToSlide(state.currentIndex - 1);
        } else if (e.key === "r" || e.key === "R") {
            goToSlide(0);
        }
    });

    // Touch swipe navigation on the stage
    const stage = document.getElementById("wrapped-stage");
    let touchStartX = null;
    stage.addEventListener(
        "touchstart",
        (e) => {
            touchStartX = e.changedTouches[0]?.clientX ?? null;
        },
        { passive: true }
    );
    stage.addEventListener(
        "touchend",
        (e) => {
            if (touchStartX === null) return;
            const dx = (e.changedTouches[0]?.clientX ?? touchStartX) - touchStartX;
            touchStartX = null;
            if (Math.abs(dx) < 45) return;
            if (dx < 0) goToSlide(state.currentIndex + 1);
            else goToSlide(state.currentIndex - 1);
        },
        { passive: true }
    );

    if (state.memberId) {
        setScope("member");
    } else {
        setScope("server");
    }
}

document.addEventListener("DOMContentLoaded", initWrapped);
