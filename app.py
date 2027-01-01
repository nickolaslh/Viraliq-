import re
import sqlite3
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed

import pandas as pd
import requests
import streamlit as st

st.set_page_config(page_title="VIRALIQ", page_icon="⚡", layout="wide")

DB_PATH = "viraliq_data.sqlite3"
API_BASE = "https://www.googleapis.com/youtube/v3"


def db():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS snapshots (
            video_id TEXT NOT NULL,
            checked_at TEXT NOT NULL,
            view_count INTEGER NOT NULL,
            title TEXT,
            channel TEXT,
            video_url TEXT,
            PRIMARY KEY(video_id, checked_at)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS tracked_videos (
            video_id TEXT PRIMARY KEY,
            added_at TEXT NOT NULL,
            note TEXT DEFAULT ''
        )
    """)
    conn.commit()
    return conn


def yt_get(endpoint, params, api_key):
    try:
        response = requests.get(
            f"{API_BASE}/{endpoint}",
            params={**params, "key": api_key},
            timeout=30,
        )
    except requests.RequestException as exc:
        raise RuntimeError(f"Nettverksfeil: {exc}") from exc

    if response.status_code != 200:
        try:
            detail = response.json().get("error", {}).get("message", response.text)
        except Exception:
            detail = response.text
        raise RuntimeError(f"YouTube API-feil ({response.status_code}): {detail}")
    return response.json()


def duration_seconds(value):
    match = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", value or "")
    if not match:
        return 0
    hours, minutes, seconds = (int(x or 0) for x in match.groups())
    return hours * 3600 + minutes * 60 + seconds


def video_ids_from_text(raw):
    ids = []
    for item in re.split(r"[\s,]+", raw.strip()):
        if not item:
            continue
        match = re.search(r"(?:youtu\.be/|youtube\.com/(?:shorts/|watch\?v=))([A-Za-z0-9_-]{11})", item)
        candidate = match.group(1) if match else item
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", candidate):
            ids.append(candidate)
    return list(dict.fromkeys(ids))


def fetch_video_details(api_key, ids):
    rows = []
    for start in range(0, len(ids), 50):
        payload = yt_get(
            "videos",
            {"part": "snippet,contentDetails,statistics", "id": ",".join(ids[start:start + 50])},
            api_key,
        )
        for video in payload.get("items", []):
            snippet = video.get("snippet", {})
            stats = video.get("statistics", {})
            vid = video["id"]
            rows.append({
                "Video ID": vid,
                "Title": snippet.get("title", ""),
                "Channel": snippet.get("channelTitle", ""),
                "Published": snippet.get("publishedAt", ""),
                "Duration (sec)": duration_seconds(video.get("contentDetails", {}).get("duration")),
                "Views": int(stats.get("viewCount", 0)),
                "Likes": int(stats.get("likeCount", 0)),
                "Comments": int(stats.get("commentCount", 0)),
                "Video": f"https://www.youtube.com/watch?v={vid}",
            })
    return rows


def scan_one_topic(api_key, topic, days, per_topic):
    after = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    search = yt_get(
        "search",
        {
            "part": "snippet",
            "type": "video",
            "q": topic,
            "order": "viewCount",
            "publishedAfter": after,
            "videoDuration": "short",
            "maxResults": per_topic,
            "regionCode": "NO",
        },
        api_key,
    )
    ids = [item["id"]["videoId"] for item in search.get("items", [])]
    if not ids:
        return []
    rows = fetch_video_details(api_key, ids)
    for row in rows:
        row["Topic"] = topic
    return rows


def scan_topics(api_key, topics, days, per_topic):
    combined, errors = [], []
    with ThreadPoolExecutor(max_workers=min(4, len(topics))) as executor:
        futures = {
            executor.submit(scan_one_topic, api_key, topic, days, per_topic): topic
            for topic in topics
        }
        for future in as_completed(futures):
            topic = futures[future]
            try:
                combined.extend(future.result())
            except Exception as exc:
                errors.append(f"{topic}: {exc}")

    unique = {}
    for row in combined:
        vid = row["Video ID"]
        if vid not in unique:
            unique[vid] = row.copy()
        elif row["Topic"] not in unique[vid]["Topic"].split(", "):
            unique[vid]["Topic"] += ", " + row["Topic"]
    return list(unique.values()), errors


def save_snapshots(rows):
    checked_at = datetime.now(timezone.utc).isoformat()
    conn = db()
    for row in rows:
        conn.execute(
            """INSERT OR REPLACE INTO snapshots
               (video_id, checked_at, view_count, title, channel, video_url)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (row["Video ID"], checked_at, row["Views"], row["Title"], row["Channel"], row["Video"]),
        )
    conn.commit()
    conn.close()


def growth_table():
    conn = db()
    history = pd.read_sql_query(
        "SELECT * FROM snapshots ORDER BY video_id, checked_at", conn
    )
    tracked = pd.read_sql_query("SELECT * FROM tracked_videos ORDER BY added_at DESC", conn)
    conn.close()

    if history.empty:
        return pd.DataFrame(), tracked

    latest_rows = []
    for video_id, group in history.groupby("video_id"):
        group = group.sort_values("checked_at")
        latest = group.iloc[-1]
        previous = group.iloc[-2] if len(group) >= 2 else None
        change = int(latest["view_count"] - previous["view_count"]) if previous is not None else None
        checked_gap = None
        if previous is not None:
            t1 = datetime.fromisoformat(previous["checked_at"])
            t2 = datetime.fromisoformat(latest["checked_at"])
            checked_gap = round((t2 - t1).total_seconds() / 3600, 1)
        latest_rows.append({
            "Title": latest["title"],
            "Channel": latest["channel"],
            "Views now": int(latest["view_count"]),
            "Views gained": change,
            "Hours between checks": checked_gap,
            "Video": latest["video_url"],
            "Video ID": video_id,
            "Last checked": latest["checked_at"],
        })
    return pd.DataFrame(latest_rows), tracked


def metric_card(col, label, value, help_text=None):
    col.metric(label, value, help=help_text)


st.markdown("""
<style>
.block-container {padding-top: 2rem; max-width: 1450px;}
.hero {padding: 1.4rem 1.6rem; border: 1px solid rgba(128,128,128,.25);
       border-radius: 18px; margin-bottom: 1.2rem;}
.hero h1 {font-size: 2.5rem; margin: 0;}
.hero p {opacity: .72; margin: .35rem 0 0 0;}
.small-muted {opacity: .65; font-size: .88rem;}
</style>
""", unsafe_allow_html=True)

st.markdown(
    '<div class="hero"><h1>⚡ VIRALIQ</h1>'
    '<p>Discover opportunities. Track momentum. Create smarter.</p></div>',
    unsafe_allow_html=True,
)

with st.sidebar:
    st.header("Connection")
    api_key = st.text_input(
        "YouTube Data API key",
        type="password",
        help="Nøkkelen brukes kun til YouTube API-kall. Ikke del den i skjermbilder eller chat.",
    )
    st.divider()
    st.caption("VIRALIQ 2.0 · Early access build")
    st.caption("Data is retrieved from the official YouTube Data API.")

discover_tab, tracker_tab, about_tab = st.tabs(
    ["🔎 Discover", "📈 Growth Tracker", "ℹ️ About VIRALIQ"]
)

with discover_tab:
    st.subheader("Discover videos across multiple niches")
    left, right = st.columns([2, 1])
    with left:
        raw_terms = st.text_area(
            "Topics / search terms — one per line",
            "supercars\nfootball skills\nAI tools\ninteresting facts\nfitness\nanimals",
            height=145,
        )
    with right:
        days = st.slider("Published within the last (days)", 1, 30, 7)
        per_topic = st.slider("Results per topic", 5, 50, 20, step=5)
        st.caption("Up to 10 topics per scan.")
        run_scan = st.button("⚡ Discover videos", type="primary", use_container_width=True)

    topics = list(dict.fromkeys(line.strip() for line in raw_terms.splitlines() if line.strip()))
    if run_scan:
        if not api_key.strip():
            st.error("Legg inn API-nøkkelen i sidefeltet først.")
        elif not topics:
            st.error("Skriv inn minst ett søketema.")
        elif len(topics) > 10:
            st.error("Bruk maksimalt 10 temaer per skanning.")
        else:
            try:
                with st.spinner(f"Searching {len(topics)} topics…"):
                    rows, errors = scan_topics(api_key.strip(), topics, days, per_topic)
                if errors:
                    st.warning("Noen søk kunne ikke fullføres:\n\n" + "\n".join(errors))
                if rows:
                    save_snapshots(rows)
                    st.session_state["discover_rows"] = rows
                    st.session_state["discover_topics"] = topics
                    st.success(f"Fant {len(rows)} unike videoer. Første måling er lagret.")
                else:
                    st.info("Ingen treff. Prøv bredere søkeord eller lengre tidsrom.")
                    st.session_state["discover_rows"] = []
            except Exception as exc:
                st.error(str(exc))

    rows = st.session_state.get("discover_rows", [])
    if rows:
        df = pd.DataFrame(rows).sort_values("Views", ascending=False)
        c1, c2, c3 = st.columns(3)
        metric_card(c1, "Unique videos", f"{len(df):,}")
        metric_card(c2, "Combined views", f"{int(df['Views'].sum()):,}")
        metric_card(c3, "Topics searched", len(st.session_state.get("discover_topics", [])))
        st.subheader("Video opportunities")
        st.dataframe(
            df[["Topic", "Title", "Channel", "Published", "Duration (sec)", "Views", "Likes", "Comments", "Video"]],
            use_container_width=True,
            hide_index=True,
            column_config={"Video": st.column_config.LinkColumn("Open video")},
        )
        csv = df.to_csv(index=False).encode("utf-8")
        st.download_button("Download results as CSV", csv, "viraliq_discovery.csv", "text/csv")
        st.caption(
            "Important: YouTube's API does not confirm that a result is a vertical Short. "
            "The short-duration filter can include other short videos. One scan creates a baseline; "
            "run another scan later to compare view counts."
        )
    else:
        st.info("Your discovered videos will appear here after a scan.")

with tracker_tab:
    st.subheader("Track video growth over time")
    st.write("Paste YouTube video links or 11-character video IDs. Separate multiple entries with commas or new lines.")
    raw_ids = st.text_area("Video links / IDs", height=100, placeholder="https://www.youtube.com/shorts/XXXXXXXXXXX")
    if st.button("＋ Add videos to tracker"):
        ids = video_ids_from_text(raw_ids)
        if not api_key.strip():
            st.error("Legg inn API-nøkkelen i sidefeltet først.")
        elif not ids:
            st.error("Fant ingen gyldige YouTube-video-ID-er.")
        else:
            try:
                details = fetch_video_details(api_key.strip(), ids)
                conn = db()
                now = datetime.now(timezone.utc).isoformat()
                for item in details:
                    conn.execute(
                        "INSERT OR IGNORE INTO tracked_videos(video_id, added_at) VALUES (?, ?)",
                        (item["Video ID"], now),
                    )
                conn.commit()
                conn.close()
                save_snapshots(details)
                st.success(f"La til / oppdaterte {len(details)} videoer.")
            except Exception as exc:
                st.error(str(exc))

    if st.button("↻ Refresh tracked videos"):
        if not api_key.strip():
            st.error("Legg inn API-nøkkelen i sidefeltet først.")
        else:
            _, tracked = growth_table()
            ids = tracked["video_id"].tolist() if not tracked.empty else []
            if not ids:
                st.info("Tracker er tom. Legg til videoer først.")
            else:
                try:
                    details = fetch_video_details(api_key.strip(), ids)
                    save_snapshots(details)
                    st.success(f"Oppdaterte målinger for {len(details)} videoer.")
                except Exception as exc:
                    st.error(str(exc))

    growth, tracked = growth_table()
    if not tracked.empty:
        st.caption(f"{len(tracked)} video(er) in your tracker")
    if not growth.empty:
        st.dataframe(
            growth[["Title", "Channel", "Views now", "Views gained", "Hours between checks", "Last checked", "Video"]],
            use_container_width=True,
            hide_index=True,
            column_config={"Video": st.column_config.LinkColumn("Open video")},
        )
        st.caption("Views gained compares the two most recent saved snapshots. It is not a live views/hour feed.")
    else:
        st.info("No growth history yet. Add videos and refresh them later to build a real growth comparison.")

with about_tab:
    st.subheader("Built for creators and trend researchers")
    a, b = st.columns(2)
    with a:
        st.markdown("**For creators**")
        st.write("Find topics, study successful videos, and build a shortlist of ideas worth researching.")
    with b:
        st.markdown("**For researchers**")
        st.write("Compare videos across niches and measure view-count changes between saved checks.")
    st.divider()
    st.markdown("**What this version does**")
    st.write("- Searches up to 10 topics in one run.")
    st.write("- Collects public video metadata from YouTube.")
    st.write("- Saves view-count snapshots in a local SQLite database.")
    st.write("- Compares the latest two snapshots for tracked videos.")
    st.markdown("**Current limitations**")
    st.write(
        "- The YouTube API does not provide a definitive Shorts-only filter or a live views-per-hour metric.\n"
        "- Historical comparisons require repeated refreshes.\n"
        "- Streamlit's local database may not be permanent across some redeployments or restarts. "
        "A hosted database is needed before offering reliable long-term tracking to paying customers."
    )

st.divider()
st.caption("VIRALIQ · Discover • Track • Create")
