const NEXT_DATA_RE = /<script id="__NEXT_DATA__"[^>]*>([\s\S]*?)<\/script>/;

const FETCH_HEADERS = {
  "User-Agent":
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
  Accept: "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
  "Accept-Language": "en-IN,en-US;q=0.9,en;q=0.8",
  "Cache-Control": "no-cache",
};

function splitCsv(value) {
  return (value || "")
    .split(",")
    .map((s) => s.trim().toLowerCase())
    .filter(Boolean);
}

export function parseServerState(nextData) {
  const serverState = nextData?.props?.pageProps?.data?.serverState || {};
  const sessionDates = [];
  const shows = [];

  for (const entry of Object.values(serverState)) {
    if (!entry || typeof entry !== "object") continue;

    for (const d of entry?.data?.sessionDates || []) {
      if (d && !sessionDates.includes(d)) sessionDates.push(d);
    }

    for (const movieBlock of entry?.arrangedSessions || []) {
      const movieData = movieBlock?.data || {};
      const movieName =
        movieBlock?.entityName ||
        movieData?.label ||
        movieData?.name ||
        "Unknown Movie";

      for (const s of movieBlock?.sessions || []) {
        const showDate = s?.showDate || "";
        const showTime = s?.showTimeText || s?.showTimeLocal || "";
        const premium = (s?.premiumLabel || "").trim();
        const screenFormat = (s?.scrnFmt || "").trim();
        const lang = (s?.lang || s?.languageLabel || "").trim();
        const sid = String(
          s?.sid || `${movieName}|${showDate}|${showTime}|${premium}`
        );

        shows.push({
          sid,
          movie: movieName,
          date: showDate,
          time: showTime,
          lang,
          screenFormat,
          premium,
          audi: s?.audi || "",
          avail: s?.avail ?? null,
          total: s?.total ?? null,
        });
      }
    }
  }

  return { sessionDates, shows };
}

async function fetchNextData(url) {
  const res = await fetch(url, { headers: FETCH_HEADERS });
  if (!res.ok) {
    throw new Error(`District returned HTTP ${res.status} for ${url}`);
  }
  const html = await res.text();
  const match = html.match(NEXT_DATA_RE);
  if (!match) {
    throw new Error(`__NEXT_DATA__ not found at ${url}`);
  }
  return JSON.parse(match[1]);
}

function withFromDate(baseUrl, dateStr) {
  const u = new URL(baseUrl);
  u.searchParams.set("fromdate", dateStr);
  return u.toString();
}

async function fetchAllTheatreShows(theatreUrl, extraDates) {
  const baseData = await fetchNextData(theatreUrl);
  const { sessionDates, shows } = parseServerState(baseData);

  const seenSids = new Set(shows.map((s) => s.sid));
  const loadedDates = new Set(shows.map((s) => s.date).filter(Boolean));
  const toFetch = [];

  for (const d of [...sessionDates, ...extraDates]) {
    if (d && !loadedDates.has(d) && !toFetch.includes(d)) {
      toFetch.push(d);
    }
  }

  for (const d of toFetch) {
    const datedData = await fetchNextData(withFromDate(theatreUrl, d));
    const more = parseServerState(datedData);
    for (const md of more.sessionDates) {
      if (!sessionDates.includes(md)) sessionDates.push(md);
    }
    for (const s of more.shows) {
      if (!seenSids.has(s.sid)) {
        seenSids.add(s.sid);
        shows.push(s);
      }
    }
  }

  return { sessionDates, shows };
}

export function matchesFilters(show, movieKeywords, formatKeywords) {
  const movieLower = show.movie.toLowerCase();
  if (
    movieKeywords.length > 0 &&
    !movieKeywords.some((kw) => movieLower.includes(kw))
  ) {
    return false;
  }

  if (formatKeywords.length > 0) {
    const fmtHaystack = `${show.premium} ${show.screenFormat} ${show.audi}`.toLowerCase();
    if (!formatKeywords.some((fk) => fmtHaystack.includes(fk))) {
      return false;
    }
  }

  return true;
}

function formatShowLine(s) {
  const tags = [s.lang, s.screenFormat, s.premium].filter(Boolean);
  const tagStr = tags.length ? ` [${tags.join(" | ")}]` : "";
  const avail =
    s.avail !== null && s.total !== null ? ` (${s.avail}/${s.total} avail)` : "";
  return `• ${s.date} ${s.time}${tagStr}${avail}`;
}

async function sendNtfy(env, { title, message, clickUrl, tags = "ticket,rotating_light" }) {
  const topic = (env.NTFY_TOPIC || "").trim();
  if (!topic) {
    throw new Error("NTFY_TOPIC secret is not configured");
  }
  const server = (env.NTFY_SERVER || "https://ntfy.sh").replace(/\/+$/, "");
  const endpoint = `${server}/${encodeURIComponent(topic)}`;

  const res = await fetch(endpoint, {
    method: "POST",
    headers: {
      Title: title.replace(/[^\x20-\x7E]/g, "") || "Ticket Alert",
      Priority: env.NTFY_PRIORITY || "urgent",
      Tags: tags,
      Click: clickUrl,
      "Content-Type": "text/plain; charset=utf-8",
    },
    body: message,
  });

  if (!res.ok) {
    throw new Error(`ntfy returned HTTP ${res.status}`);
  }
}

export async function checkAndNotify(env) {
  const theatreName = env.THEATRE_NAME || "V Celluloids V EPIQ (Sullurpeta)";
  const theatreUrl =
    env.THEATRE_URL ||
    "https://www.district.in/movies/v-celluloids-v-epiq-psr-nellore-sullurpeta-CD18460";
  const movieKeywords = splitCsv(env.MOVIE_KEYWORDS || "doomsday");
  const formatKeywords = splitCsv(env.FORMAT_KEYWORDS || "");
  const extraDates = splitCsv(env.TARGET_DATES || "");

  const { sessionDates, shows } = await fetchAllTheatreShows(theatreUrl, extraDates);
  const matched = shows.filter((s) =>
    matchesFilters(s, movieKeywords, formatKeywords)
  );

  const seenMap = env.SEEN_KV
    ? (await env.SEEN_KV.get("seen_shows", "json")) || {}
    : {};

  const freshShows = matched.filter((s) => !seenMap[`${theatreUrl}|${s.sid}`]);

  if (freshShows.length > 0) {
    const titles = [...new Set(freshShows.map((s) => s.movie))].sort();
    const lines = freshShows.slice(0, 12).map((s) => `${s.movie}\n${formatShowLine(s)}`);
    if (freshShows.length > 12) {
      lines.push(`...and ${freshShows.length - 12} more show(s).`);
    }
    lines.push(`\nBook now: ${theatreUrl}`);

    await sendNtfy(env, {
      title: `TICKETS OPEN: ${titles.join(", ")} @ ${theatreName}`,
      message: lines.join("\n"),
      clickUrl: theatreUrl,
    });

    const now = new Date().toISOString();
    for (const s of freshShows) {
      seenMap[`${theatreUrl}|${s.sid}`] = {
        movie: s.movie,
        date: s.date,
        time: s.time,
        premium: s.premium,
        notifiedAt: now,
      };
    }

    if (env.SEEN_KV) {
      await env.SEEN_KV.put("seen_shows", JSON.stringify(seenMap));
    }
  }

  const summary = {
    checkedAt: new Date().toISOString(),
    theatreName,
    sessionDates,
    totalShows: shows.length,
    matchedCount: matched.length,
    newlyNotifiedCount: freshShows.length,
  };

  if (env.SEEN_KV) {
    await env.SEEN_KV.put("last_status", JSON.stringify(summary));
  }

  return summary;
}

export default {
  async scheduled(_event, env, ctx) {
    ctx.waitUntil(
      checkAndNotify(env).catch((err) => {
        console.error("Scheduled check failed:", err);
      })
    );
  },

  async fetch(request, env) {
    const url = new URL(request.url);
    try {
      if (url.pathname === "/test-notify") {
        const theatreUrl =
          env.THEATRE_URL ||
          "https://www.district.in/movies/v-celluloids-v-epiq-psr-nellore-sullurpeta-CD18460";
        await sendNtfy(env, {
          title: "Cloudflare Worker Test Alert",
          message: `Worker is live and watching ${env.THEATRE_NAME || "V Celluloids V EPIQ"}!`,
          clickUrl: theatreUrl,
          tags: "white_check_mark,ticket",
        });
        return Response.json({ ok: true, message: "Test notification sent" });
      }

      if (url.pathname === "/check") {
        const summary = await checkAndNotify(env);
        return Response.json({ ok: true, ...summary });
      }

      const lastStatus = env.SEEN_KV
        ? await env.SEEN_KV.get("last_status", "json")
        : null;
      return Response.json({
        ok: true,
        service: "doomsday-ticket-tracker",
        endpoints: ["/check", "/test-notify"],
        lastStatus,
      });
    } catch (err) {
      return Response.json(
        { ok: false, error: err?.message || String(err) },
        { status: 500 }
      );
    }
  },
};
