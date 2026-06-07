import streamlit as st
import sqlite3
import pandas as pd
import numpy as np
from datetime import datetime, timedelta, date
import plotly.express as px
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import os
import json
import config

DB_NAME = config.DB_PATH

# Load config options from centralized module
MERGE_GAP = timedelta(seconds=config.MERGE_GAP_SECONDS)
CROSS_PROJECT_MERGE = config.CROSS_PROJECT_MERGE


st.set_page_config(
    page_title="Devlog Tracker",
    page_icon="⏱️",
    layout="wide"
)

st.title("⏱️ Devlog Tracking Dashboard")
st.markdown("Monitor your ongoing and past coding sessions.")

# --- Data Loading ---
@st.cache_data(ttl=5)
def load_data():
    if not os.path.exists(DB_NAME):
        return pd.DataFrame()

    try:
        conn = sqlite3.connect(DB_NAME)
        try:
            # Try to get category as well
            query = "SELECT id, project, git_branch, category, start_time, end_time, duration FROM sessions ORDER BY id DESC"
            df = pd.read_sql_query(query, conn)
        except sqlite3.OperationalError:
            # Fallback for old schema
            query = "SELECT id, project, git_branch, start_time, end_time, duration FROM sessions ORDER BY id DESC"
            df = pd.read_sql_query(query, conn)
            df['category'] = 'default'

        conn.close()

        if not df.empty:
            df['duration_sec'] = df['duration'].fillna(0).astype(int)
            df['duration_str'] = df['duration_sec'].apply(lambda x: str(timedelta(seconds=int(x))))

            # Keep raw datetime for analytics before formatting
            df['start_dt'] = pd.to_datetime(df['start_time'], format='mixed', errors='coerce')
            df['start_time_fmt'] = df['start_dt'].dt.strftime('%Y-%m-%d %H:%M:%S')

            df['end_dt'] = pd.to_datetime(df['end_time'], format='mixed', errors='coerce')
            df['end_time_fmt'] = df['end_dt'].dt.strftime('%Y-%m-%d %H:%M:%S')

        return df
    except Exception as e:
        st.error(f"Error loading database: {e}")
        return pd.DataFrame()

def get_active_session():
    """Reads the live session state dumped by tracker.py"""
    live_file = config.ACTIVE_SESSION_FILE
    if os.path.exists(live_file):
        try:
            with open(live_file, "r") as f:
                data = json.load(f)
                start = datetime.fromisoformat(data['start_time'])
                duration = datetime.now() - start
                duration_str = str(duration).split('.')[0]
                return data, duration_str
        except Exception:
            pass
    return None, None

# --- Helper Functions ---
def compute_deep_work_sessions(df):
    """Merge consecutive sessions (gap ≤ MERGE_GAP) and sum those ≥ 15 min."""
    if df.empty:
        return 0, 0

    # Ensure we have valid datetimes
    df = df.dropna(subset=['start_dt', 'duration_sec'])
    if df.empty: return 0, 0

    sorted_df = df.sort_values('start_dt').copy()
    sorted_df['end_dt_calc'] = sorted_df['start_dt'] + pd.to_timedelta(sorted_df['duration_sec'], unit='s')

    merged = []
    for _, row in sorted_df.iterrows():
        # Check gap
        if merged and (row['start_dt'] - merged[-1]['end_dt']) <= MERGE_GAP:
            # Check project match if strict merging is enabled
            if CROSS_PROJECT_MERGE or row['project'] == merged[-1]['project']:
                merged[-1]['end_dt'] = max(merged[-1]['end_dt'], row['end_dt_calc'])
            else:
                merged.append({'project': row['project'], 'start_dt': row['start_dt'], 'end_dt': row['end_dt_calc']})
        else:
            merged.append({'project': row['project'], 'start_dt': row['start_dt'], 'end_dt': row['end_dt_calc']})

    deep_count = 0
    deep_sec = 0
    for s in merged:
        dur = (s['end_dt'] - s['start_dt']).total_seconds()
        if dur >= 900: # 15 minutes
            deep_count += 1
            deep_sec += dur

    return deep_count, deep_sec


def get_deep_work_blocks(df):
    """Return sorted list of deep-work blocks (≥15 min merged sessions) as dicts."""
    if df.empty:
        return []

    df = df.dropna(subset=['start_dt', 'duration_sec'])
    if df.empty:
        return []

    sorted_df = df.sort_values('start_dt').copy()
    sorted_df['end_dt_calc'] = sorted_df['start_dt'] + pd.to_timedelta(sorted_df['duration_sec'], unit='s')

    merged = []
    for _, row in sorted_df.iterrows():
        if merged and (row['start_dt'] - merged[-1]['end_dt']) <= MERGE_GAP:
            if CROSS_PROJECT_MERGE or row['project'] == merged[-1]['project']:
                merged[-1]['end_dt'] = max(merged[-1]['end_dt'], row['end_dt_calc'])
            else:
                merged.append({'project': row['project'], 'start_dt': row['start_dt'], 'end_dt': row['end_dt_calc']})
        else:
            merged.append({'project': row['project'], 'start_dt': row['start_dt'], 'end_dt': row['end_dt_calc']})

    blocks = []
    for s in merged:
        dur = (s['end_dt'] - s['start_dt']).total_seconds()
        if dur >= 900:
            blocks.append({
                'project': s['project'],
                'start_dt': s['start_dt'],
                'duration_sec': dur,
            })
    return sorted(blocks, key=lambda x: x['duration_sec'], reverse=True)


def build_calendar_pivot(daily_df, n_weeks=52):
    """Build a 7×n_weeks pivot matrix for GitHub-style heatmap.
    Always renders a full n_weeks grid ending today, filling missing days with 0."""
    # Build full date spine: n_weeks ending this Monday (inclusive)
    today = pd.Timestamp.today().normalize()
    # End on the Saturday of this week so the grid ends flush
    end_date   = today + pd.to_timedelta(6 - today.dayofweek, unit='D')
    start_date = end_date - pd.Timedelta(weeks=n_weeks) + pd.Timedelta(days=1)

    all_dates = pd.date_range(start=start_date, end=end_date, freq='D')
    spine = pd.DataFrame({'date': all_dates})
    spine['date_only'] = spine['date'].dt.date

    # Merge actual data onto spine
    daily_df2 = daily_df.copy()
    daily_df2['date_only'] = pd.to_datetime(daily_df2['date_only']).dt.date
    spine = spine.merge(daily_df2[['date_only', 'Hours']], on='date_only', how='left').fillna(0)

    spine['dow']         = spine['date'].dt.dayofweek  # 0=Mon, 6=Sun
    spine['week_monday'] = (spine['date'] - pd.to_timedelta(spine['dow'], unit='D')).dt.date

    pivot = spine.pivot_table(
        index='dow', columns='week_monday',
        values='Hours', aggfunc='sum', fill_value=0
    )
    pivot = pivot.reindex(range(7), fill_value=0)
    day_labels  = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']
    week_labels = [str(w) for w in pivot.columns.tolist()]
    return pivot.values, week_labels, day_labels


def compute_context_switches(df):
    """Compute average project switches per coding day."""
    if df.empty:
        return 0.0, 'Low'

    sorted_df = df.sort_values(['date_only', 'id'])

    def _switches(grp):
        projects = grp['project'].tolist()
        return sum(1 for i in range(1, len(projects)) if projects[i] != projects[i - 1])

    try:
        sw = sorted_df.groupby('date_only').apply(_switches, include_groups=False)
    except TypeError:
        # Older pandas without include_groups
        sw = sorted_df.groupby('date_only').apply(_switches)

    avg = float(sw.mean()) if not sw.empty else 0.0
    level = 'Low' if avg < 1 else ('Medium' if avg < 3 else 'High')
    return round(avg, 2), level


def build_weekly_report(df, weekly_goal_sec):
    """Build a week-by-week report DataFrame and markdown string."""
    if df.empty:
        return pd.DataFrame(), ''

    work_df = df.copy()
    work_df['dt'] = pd.to_datetime(work_df['date_only'])
    work_df['week_monday'] = (
        work_df['dt'] - pd.to_timedelta(work_df['dt'].dt.dayofweek, unit='D')
    ).dt.date

    rows = []
    for wk_start, wk_grp in work_df.groupby('week_monday'):
        total_sec = wk_grp['duration_sec'].sum()
        _, dw_sec = compute_deep_work_sessions(wk_grp)
        focus_pct = (dw_sec / total_sec * 100) if total_sec > 0 else 0

        day_totals = wk_grp.groupby('date_only')['duration_sec'].sum()
        best_day = str(day_totals.idxmax()) if not day_totals.empty else 'N/A'

        proj_totals = wk_grp.groupby('project')['duration_sec'].sum()
        top_proj = proj_totals.idxmax() if not proj_totals.empty else 'N/A'

        rows.append({
            'Week': str(wk_start),
            'Total Hours': round(total_sec / 3600, 1),
            'Deep Work': fmt_duration(int(dw_sec)),
            'Focus %': f'{focus_pct:.0f}%',
            'Best Day': best_day,
            'Top Project': top_proj,
            '_total_sec': total_sec,
        })

    if not rows:
        return pd.DataFrame(), ''

    report_df = pd.DataFrame(rows)
    best_week_idx = int(report_df['_total_sec'].idxmax())

    # Build markdown
    md_lines = [
        '# DevLog Weekly Report',
        '',
        '| Week | Total Hours | Deep Work | Focus % | Best Day | Top Project |',
        '|------|-------------|-----------|---------|----------|-------------|',
    ]
    for i, row in report_df.iterrows():
        marker = ' ⭐' if i == best_week_idx else ''
        md_lines.append(
            f"| {row['Week']}{marker} | {row['Total Hours']}h | "
            f"{row['Deep Work']} | {row['Focus %']} | "
            f"{row['Best Day']} | {row['Top Project']} |"
        )
    md_str = '\n'.join(md_lines)
    return report_df.drop(columns=['_total_sec']), md_str


def compute_streak(dates_series):
    """Compute current and longest streak of consecutive coding days."""
    if dates_series.empty:
        return 0, 0
    unique_dates = sorted(dates_series.unique())
    if len(unique_dates) == 0:
        return 0, 0

    # Convert to date objects
    unique_dates = [pd.Timestamp(d).date() if not isinstance(d, date) else d for d in unique_dates]

    today = date.today()

    # Compute longest streak
    longest = 1
    current = 1
    for i in range(1, len(unique_dates)):
        if (unique_dates[i] - unique_dates[i-1]).days == 1:
            current += 1
            longest = max(longest, current)
        else:
            current = 1
    longest = max(longest, current)

    # Compute current streak (must include today or yesterday)
    if unique_dates[-1] < today - timedelta(days=1):
        current_streak = 0
    else:
        current_streak = 1
        for i in range(len(unique_dates) - 2, -1, -1):
            if (unique_dates[i+1] - unique_dates[i]).days == 1:
                current_streak += 1
            else:
                break

    return current_streak, longest

def fmt_duration(seconds):
    """Format seconds into a human-readable string."""
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    elif seconds < 3600:
        return f"{seconds // 60}m {seconds % 60}s"
    else:
        h = seconds // 3600
        m = (seconds % 3600) // 60
        return f"{h}h {m}m"


df = load_data()
full_df = df.copy()  # unfiltered snapshot for week-over-week delta

# --- Live Active Session Banner (auto-refreshes every 30s) ---
@st.fragment(run_every=30)
def _live_banner():
    active_data, active_duration = get_active_session()
    if active_data:
        _start = datetime.fromisoformat(active_data['start_time'])
        _active_sec = (datetime.now() - _start).total_seconds()
        _msg = (
            f"⚡ **Currently Tracking:** `{active_data['project']}` "
            f"({active_data.get('category', 'default')}) | "
            f"Branch: *{active_data.get('git_branch') or 'N/A'}* | "
            f"**Active for:** {active_duration}"
        )
        if _active_sec >= 3600:
            st.success(_msg + "  🔥 Great focus! Keep it up.")
        else:
            st.info(_msg)
    else:
        st.caption("No active session detected. Waiting for file changes...")

_live_banner()

# --- Sidebar Filters ---
st.sidebar.header("Filters")

# Goal defaults (used if df is empty)
daily_goal_sec  = int(config.DAILY_GOAL_HOURS * 3600)
weekly_goal_sec = int(config.WEEKLY_GOAL_HOURS * 3600)

if not df.empty:
    df['date_only'] = df['start_dt'].dt.date
    min_date = df['date_only'].min()
    max_date = df['date_only'].max()

    # Default to ALL TIME — only filter if user changes the picker
    date_range = st.sidebar.date_input("Date Range", value=(min_date, max_date))

    if isinstance(date_range, (list, tuple)) and len(date_range) == 2:
        start_date, end_date = date_range
        df = df[(df['date_only'] >= start_date) & (df['date_only'] <= end_date)]
    elif isinstance(date_range, date):
        df = df[df['date_only'] == date_range]

    # Category filter
    all_categories = sorted(df['category'].fillna('default').unique().tolist())
    selected_categories = st.sidebar.multiselect("Categories", all_categories, default=all_categories)
    if selected_categories:
        df = df[df['category'].isin(selected_categories)]

    # Project filter
    all_projects = sorted(df['project'].unique().tolist())
    selected_projects = st.sidebar.multiselect("Projects", all_projects, default=all_projects)
    if selected_projects:
        df = df[df['project'].isin(selected_projects)]

    # Goals
    st.sidebar.divider()
    st.sidebar.subheader("🎯 Goals")
    daily_goal_hours  = st.sidebar.number_input(
        "Daily Goal (hours)", min_value=0.5, max_value=24.0,
        value=float(config.DAILY_GOAL_HOURS), step=0.5
    )
    weekly_goal_hours = st.sidebar.number_input(
        "Weekly Goal (hours)", min_value=1.0, max_value=168.0,
        value=float(config.WEEKLY_GOAL_HOURS), step=1.0
    )
    daily_goal_sec  = int(daily_goal_hours * 3600)
    weekly_goal_sec = int(weekly_goal_hours * 3600)

# --- Top Level Metrics ---
if not df.empty:
    mcol1, mcol2, mcol3, mcol4, mcol5 = st.columns(5)

    total_sessions = len(df)
    total_time_sec = df['duration_sec'].sum()
    total_time_str = fmt_duration(total_time_sec)
    unique_projects = df['project'].nunique()
    avg_session_sec = df['duration_sec'].mean()

    # Deep work metrics
    deep_work_count, deep_work_sec = compute_deep_work_sessions(df)
    deep_work_hours_str = f"{deep_work_sec / 3600:.1f}h" if deep_work_sec > 0 else "0h"
    focus_pct = (deep_work_sec / total_time_sec * 100) if total_time_sec > 0 else 0

    merge_gap_min = MERGE_GAP.total_seconds() / 60
    merge_desc = f"gap ≤ {merge_gap_min:.0f}m"
    if CROSS_PROJECT_MERGE: merge_desc += ", cross-project"

    # Week-over-week delta on total time
    _wow_delta_str = None
    try:
        _period_days = (end_date - start_date).days + 1
        _prev_start  = start_date - timedelta(days=_period_days)
        _prev_end    = start_date - timedelta(days=1)
        if not full_df.empty:
            if 'date_only' not in full_df.columns:
                full_df['date_only'] = full_df['start_dt'].dt.date
            _prev_sec = full_df[
                (full_df['date_only'] >= _prev_start) &
                (full_df['date_only'] <= _prev_end)
            ]['duration_sec'].sum()
            if _prev_sec > 0:
                _wow_pct = ((total_time_sec - _prev_sec) / _prev_sec) * 100
                _wow_delta_str = f"{_wow_pct:+.0f}% vs prev period"
    except Exception:
        pass

    # Most active project
    _proj_sums = df.groupby('project')['duration_sec'].sum()
    _most_active_proj = _proj_sums.idxmax() if not _proj_sums.empty else 'N/A'
    _most_active_sec  = int(_proj_sums.max()) if not _proj_sums.empty else 0

    mcol1.metric("Total Time", total_time_str, delta=_wow_delta_str,
                 help="Total time spent coding across all sessions in the selected range. Delta shows change vs the previous equal-length period.")
    mcol2.metric("Avg Session", fmt_duration(avg_session_sec),
                 help="Average duration of a single coding session. A higher number means longer, more sustained work blocks.")
    mcol3.metric("Deep Work", deep_work_hours_str,
                 help=f"Hours spent in focused blocks ≥ 15 min. Consecutive sessions with a gap ≤ {merge_gap_min:.0f}m are merged into one block. ({merge_desc})")
    mcol4.metric("Focus Score", f"{focus_pct:.0f}%",
                 help="Deep Work Hours ÷ Total Hours. A higher % means more of your time was spent in sustained, uninterrupted focus rather than short scattered sessions.")
    mcol5.metric("Most Active", _most_active_proj,
                 help=f"Project with the most total coding time in this period. Total: {fmt_duration(_most_active_sec)}")

    # Streak row
    current_streak, longest_streak = compute_streak(df['date_only'])

    scol1, scol2, scol3, scol4 = st.columns(4)

    today = date.today()
    yesterday = today - timedelta(days=1)
    today_sec = df[df['date_only'] == today]['duration_sec'].sum()
    yesterday_sec = df[df['date_only'] == yesterday]['duration_sec'].sum()
    delta_str = None
    if yesterday_sec > 0:
        delta_pct = ((today_sec - yesterday_sec) / yesterday_sec) * 100
        delta_str = f"{delta_pct:+.0f}%"

    scol1.metric("🔥 Current Streak", f"{current_streak} day{'s' if current_streak != 1 else ''}",
                 help="Number of consecutive days you've coded. Resets if you miss a full day.")
    scol2.metric("🏆 Longest Streak", f"{longest_streak} day{'s' if longest_streak != 1 else ''}",
                 help="Your all-time record of consecutive coding days.")
    scol3.metric("📅 Today", fmt_duration(today_sec), delta=delta_str,
                 help="Total coding time logged today. Delta shows % change vs yesterday.")
    scol4.metric("📅 Yesterday", fmt_duration(yesterday_sec),
                 help="Total coding time logged yesterday.")

    # Daily goal progress bar
    _today_pct = min(today_sec / daily_goal_sec, 1.0) if daily_goal_sec > 0 else 0.0
    _goal_remaining = max(daily_goal_sec - today_sec, 0)
    _goal_text = (
        f"**Today's Goal:** {fmt_duration(today_sec)} / {fmt_duration(daily_goal_sec)} — "
        + (f"{fmt_duration(_goal_remaining)} remaining" if _goal_remaining > 0 else "✅ Goal reached!")
    )
    st.markdown(_goal_text)
    st.progress(_today_pct)

    st.divider()

# --- Main Content Area ---
tab1, tab2, tab3, tab4 = st.tabs(["📋 Session Log", "📊 Analytics", "🧠 Insights", "📅 Weekly Report"])

# ─────────────────────────────────────────────────────────────────────────────
# TAB 1 — Session Log
# ─────────────────────────────────────────────────────────────────────────────
with tab1:
    col_refresh, _ = st.columns([1, 5])
    with col_refresh:
        if st.button("🔄 Refresh Data"):
            st.cache_data.clear()
            st.rerun()

    if df.empty:
        st.info("No tracking data available for this range. Start coding to log sessions!")
    else:
        display_df = df[['id', 'project', 'category', 'git_branch',
                         'start_time_fmt', 'end_time_fmt', 'duration_str']].copy()
        display_df['git_branch'] = display_df['git_branch'].fillna('N/A')
        display_df.columns = ['ID', 'Project', 'Category', 'Git Branch',
                               'Start Time', 'End Time', 'Duration']

        st.dataframe(display_df, use_container_width=True, hide_index=True)

        # Session summary stats
        st.markdown("#### 📊 Session Summary")
        _s1, _s2, _s3 = st.columns(3)
        _s1.metric("Min Duration",    fmt_duration(int(df['duration_sec'].min())),
                   help="The shortest session recorded. Very short sessions (a few seconds) are usually quick file saves that triggered the tracker.")
        _s2.metric("Max Duration",    fmt_duration(int(df['duration_sec'].max())),
                   help="The longest single session recorded in the selected range.")
        _s3.metric("Median Duration", fmt_duration(int(df['duration_sec'].median())),
                   help="Half your sessions are shorter than this, half are longer. A better 'typical session' measure than the average, since it isn't skewed by outliers.")


# ─────────────────────────────────────────────────────────────────────────────
# TAB 2 — Analytics
# ─────────────────────────────────────────────────────────────────────────────
with tab2:
    if not df.empty and df['duration_sec'].sum() > 0:

        # ── Daily data shared by multiple charts ──────────────────────────────
        heatmap_data = df.groupby('date_only')['duration_sec'].sum().reset_index()
        heatmap_data['Hours'] = heatmap_data['duration_sec'] / 3600
        heatmap_data = heatmap_data.sort_values('date_only')
        heatmap_data['7d_Avg'] = heatmap_data['Hours'].rolling(window=7, min_periods=1).mean()
        heatmap_data['cumulative_hours'] = heatmap_data['Hours'].cumsum()

        # ── GitHub-style Calendar Heatmap — always full 52-week grid ─────────
        st.subheader("📆 Coding Activity Heatmap")
        # Use full_df (all-time) so the grid always shows 52 weeks regardless of filters
        _cal_full = full_df.copy()
        if 'date_only' not in _cal_full.columns:
            _cal_full['date_only'] = _cal_full['start_dt'].dt.date
        _cal_daily = _cal_full.groupby('date_only')['duration_sec'].sum().reset_index()
        _cal_daily['Hours'] = _cal_daily['duration_sec'] / 3600
        _z, _week_labels, _day_labels = build_calendar_pivot(_cal_daily, n_weeks=52)

        # Build month tick labels on top axis (like GitHub)
        _month_ticks_x = []
        _month_ticks_labels = []
        _seen_months = set()
        for i, wl in enumerate(_week_labels):
            try:
                _wdate = pd.to_datetime(wl)
                _mon = _wdate.strftime('%b')
                if _mon not in _seen_months:
                    _month_ticks_x.append(wl)
                    _month_ticks_labels.append(_mon)
                    _seen_months.add(_mon)
            except Exception:
                pass

        # Custom dark colorscale: empty=dark grey, active=github greens
        _github_colorscale = [
            [0.0,  '#161b22'],   # empty day — dark bg like GitHub
            [0.01, '#0e4429'],   # very light activity
            [0.25, '#006d32'],
            [0.55, '#26a641'],
            [1.0,  '#39d353'],   # max activity — bright green
        ]

        fig_cal = go.Figure(go.Heatmap(
            z=_z,
            x=_week_labels,
            y=_day_labels,
            colorscale=_github_colorscale,
            hovertemplate='%{x}<br>%{y}<br>%{z:.1f}h<extra></extra>',
            xgap=4,
            ygap=4,
            zmin=0,
            showscale=False,
        ))
        fig_cal.update_layout(
            height=200,
            margin=dict(t=30, b=5, l=40, r=10),
            paper_bgcolor='rgba(0,0,0,0)',
            plot_bgcolor='rgba(0,0,0,0)',
            yaxis=dict(
                autorange='reversed',
                tickfont=dict(size=11),
                showgrid=False,
                zeroline=False,
                fixedrange=True,
            ),
            xaxis=dict(
                tickvals=_month_ticks_x,
                ticktext=_month_ticks_labels,
                tickfont=dict(size=11),
                side='top',
                showgrid=False,
                zeroline=False,
                fixedrange=True,
            ),
        )
        st.plotly_chart(fig_cal, use_container_width=True)
        st.caption("Each square is one day. Darker green = more hours coded. Dark/empty squares = no activity. Always shows the last 52 weeks.")

        # ── Daily Hours + 7d Avg + Cumulative ───────────────────────────────
        st.subheader("📈 Daily Hours + 7-Day Rolling Average")
        fig_daily = make_subplots(specs=[[{'secondary_y': True}]])

        fig_daily.add_trace(go.Bar(
            x=heatmap_data['date_only'],
            y=heatmap_data['Hours'],
            name='Daily Hours',
            marker_color=heatmap_data['Hours'].tolist(),
            marker_colorscale='Blues',
            hovertemplate='%{y:.1f}h<extra></extra>',
        ), secondary_y=False)

        fig_daily.add_trace(go.Scatter(
            x=heatmap_data['date_only'],
            y=heatmap_data['7d_Avg'],
            name='7d Avg',
            mode='lines',
            line=dict(color='orange', width=2),
            hovertemplate='%{y:.1f}h (7d avg)<extra></extra>',
        ), secondary_y=False)

        fig_daily.add_trace(go.Scatter(
            x=heatmap_data['date_only'],
            y=heatmap_data['cumulative_hours'],
            name='Cumulative Hours',
            mode='lines',
            line=dict(color='purple', width=2, dash='dot'),
            hovertemplate='%{y:.1f}h cumulative<extra></extra>',
        ), secondary_y=True)

        fig_daily.update_yaxes(title_text='Hours', secondary_y=False)
        fig_daily.update_yaxes(title_text='Cumulative Hours', secondary_y=True)
        fig_daily.update_layout(
            margin=dict(t=10),
            xaxis_title='Date',
            legend=dict(orientation='h', yanchor='bottom', y=1.02, xanchor='right', x=1),
        )
        st.plotly_chart(fig_daily, use_container_width=True)
        st.caption("Blue bars = hours coded each day. Orange line = 7-day rolling average (smooths out irregular days). Purple dotted line (right axis) = total cumulative hours over time.")
        st.divider()

        # ── Category & Project donuts ─────────────────────────────────────────
        col_chart1, col_chart2 = st.columns(2)

        with col_chart1:
            st.subheader("📁 Time per Category")
            cat_time = df.groupby('category')['duration_sec'].sum().reset_index()
            cat_time['Hours'] = cat_time['duration_sec'] / 3600
            fig_cat = px.pie(
                cat_time,
                values='Hours',
                names='category',
                hole=0.4,
                color_discrete_sequence=px.colors.sequential.Teal,
            )
            fig_cat.update_traces(textposition='inside', textinfo='percent+label')
            st.plotly_chart(fig_cat, use_container_width=True)
            st.caption("How your coding time splits across categories (e.g. work vs personal). Categories are set in config.json under watch_roots.")

        with col_chart2:
            st.subheader("🗂️ Time per Project")
            project_time = df.groupby('project')['duration_sec'].sum().reset_index()
            project_time['Hours'] = project_time['duration_sec'] / 3600
            fig_proj = px.pie(
                project_time,
                values='Hours',
                names='project',
                hole=0.4,
                color_discrete_sequence=px.colors.sequential.Purp,
            )
            fig_proj.update_traces(textposition='inside', textinfo='percent+label')
            st.plotly_chart(fig_proj, use_container_width=True)
            st.caption("Share of total coding time per project. Hover a slice to see exact hours.")

        st.divider()

        # ── Git Branch Breakdown ─────────────────────────────────────────────
        st.subheader("🌿 Time per Branch per Project")
        _branch_df = df[df['git_branch'].notna()].copy()
        if not _branch_df.empty:
            _branch_agg = (
                _branch_df.groupby(['project', 'git_branch'])['duration_sec']
                .sum().reset_index()
            )
            _branch_agg['Hours'] = _branch_agg['duration_sec'] / 3600
            _proj_totals = (
                _branch_agg.groupby('project')['duration_sec']
                .sum().rename('proj_total')
            )
            _branch_agg = _branch_agg.join(_proj_totals, on='project')
            _branch_agg['pct'] = _branch_agg['duration_sec'] / _branch_agg['proj_total'] * 100
            _branch_agg.loc[_branch_agg['pct'] < 5, 'git_branch'] = 'other'
            _branch_agg = (
                _branch_agg.groupby(['project', 'git_branch'])['Hours']
                .sum().reset_index()
            )
            fig_branch = px.bar(
                _branch_agg, x='project', y='Hours', color='git_branch',
                barmode='stack',
                labels={'project': 'Project', 'Hours': 'Hours', 'git_branch': 'Branch'},
                color_discrete_sequence=px.colors.qualitative.Safe,
            )
            fig_branch.update_layout(
                margin=dict(t=10),
                legend_title='Branch',
                xaxis_title='Project',
                yaxis_title='Hours',
            )
            st.plotly_chart(fig_branch, use_container_width=True)
            st.caption("Time spent on each git branch, broken down per project. Branches making up less than 5% of a project's total are grouped into 'other'.")
        else:
            st.caption("No branch data available in the selected range.")

        # ── Category × Project Cross-Tab ─────────────────────────────────────
        st.subheader("🗂️ Time per Project by Category")
        _cat_proj = df.groupby(['project', 'category'])['duration_sec'].sum().reset_index()
        _cat_proj['Hours'] = _cat_proj['duration_sec'] / 3600
        fig_cat_proj = px.bar(
            _cat_proj, x='project', y='Hours', color='category',
            barmode='stack',
            labels={'project': 'Project', 'Hours': 'Hours', 'category': 'Category'},
            color_discrete_sequence=px.colors.qualitative.Pastel,
        )
        fig_cat_proj.update_layout(margin=dict(t=10))
        st.plotly_chart(fig_cat_proj, use_container_width=True)
        st.caption("Shows which category (work/personal/etc.) each project belongs to. Useful once you configure multiple categories in watch_roots.")
        st.divider()

        # ── Peak Hours & Day-of-Week ─────────────────────────────────────────
        col_peak, col_dow = st.columns(2)

        with col_peak:
            st.subheader("🕐 Peak Coding Hours")
            df['hour'] = df['start_dt'].dt.hour
            hour_data = df.groupby('hour')['duration_sec'].sum().reset_index()
            all_hours = pd.DataFrame({'hour': range(24)})
            hour_data = all_hours.merge(hour_data, on='hour', how='left').fillna(0)
            hour_data['Minutes'] = hour_data['duration_sec'] / 60
            hour_data['Label'] = hour_data['hour'].apply(lambda h: f"{int(h):02d}:00")

            fig_peak = px.bar(
                hour_data,
                x='Label',
                y='Minutes',
                labels={'Label': 'Hour of Day', 'Minutes': 'Minutes'},
                color='Minutes',
                color_continuous_scale='Sunset',
            )
            fig_peak.update_layout(margin=dict(t=10), showlegend=False)
            st.plotly_chart(fig_peak, use_container_width=True)
            st.caption("Which hours of the day you code the most. Taller bars = more total minutes coded at that hour across all days.")

        with col_dow:
            st.subheader("📅 Day-of-Week Pattern")
            day_order = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']
            df['day_name'] = df['start_dt'].dt.day_name()
            dow_data = df.groupby('day_name')['duration_sec'].sum().reset_index()
            dow_data['Hours'] = dow_data['duration_sec'] / 3600
            all_days = pd.DataFrame({'day_name': day_order})
            dow_data = all_days.merge(dow_data, on='day_name', how='left').fillna(0)

            fig_dow = px.bar(
                dow_data,
                x='day_name',
                y='Hours',
                labels={'day_name': 'Day', 'Hours': 'Hours'},
                color='Hours',
                color_continuous_scale='Tealgrn',
                category_orders={'day_name': day_order},
            )
            fig_dow.update_layout(margin=dict(t=10))
            st.plotly_chart(fig_dow, use_container_width=True)
            st.caption("Total hours coded per day of the week. Shows your most and least productive days.")

        st.divider()

        # ── Session Duration Histogram ────────────────────────────────────────
        st.subheader("📊 Session Duration Distribution")
        _dur_df = df[df['duration_sec'] > 0].copy()
        _dur_df['duration_min'] = _dur_df['duration_sec'] / 60
        fig_hist = px.histogram(
            _dur_df, x='duration_min',
            labels={'duration_min': 'Duration (minutes)', 'count': 'Sessions'},
            color_discrete_sequence=['#636EFA'],
        )
        fig_hist.update_traces(xbins=dict(size=5))
        fig_hist.update_layout(
            margin=dict(t=10),
            bargap=0.05,
            xaxis_title='Duration (minutes)',
            yaxis_title='Session Count',
        )
        st.plotly_chart(fig_hist, use_container_width=True)
        st.caption("How long your sessions typically are, grouped into 5-minute bins. A spike at 5–10 min means many short sessions; a spike at 30–60 min means deep work blocks.")

        st.divider()

        # ── Gantt-style Session Timeline ─────────────────────────────────────
        st.subheader("🗓️ Session Timeline (last 30 days)")
        _cutoff_dt = pd.Timestamp.now() - pd.Timedelta(days=30)
        _gantt_df = df[df['start_dt'] >= _cutoff_dt].copy()
        if not _gantt_df.empty and _gantt_df['end_dt'].notna().any():
            _gantt_df = _gantt_df.dropna(subset=['start_dt', 'end_dt'])
            _gantt_df = _gantt_df.sort_values('start_dt')
            fig_gantt = px.timeline(
                _gantt_df,
                x_start='start_dt',
                x_end='end_dt',
                y='project',
                color='category',
                hover_data={'duration_str': True, 'git_branch': True,
                            'start_dt': False, 'end_dt': False},
                labels={'project': 'Project', 'category': 'Category'},
                color_discrete_sequence=px.colors.qualitative.Set2,
            )
            fig_gantt.update_yaxes(autorange='reversed')
            fig_gantt.update_layout(
                margin=dict(t=10),
                xaxis_title='Time',
                yaxis_title='Project',
            )
            st.plotly_chart(fig_gantt, use_container_width=True)
            st.caption("Each bar is one session. Width = duration. Rows = projects. Color = category. Hover a bar to see exact duration and git branch. Limited to the last 30 days to keep it readable.")
        else:
            st.caption("No sessions in the last 30 days for timeline.")

    else:
        st.info("Not enough data for analytics yet.")


# ─────────────────────────────────────────────────────────────────────────────
# TAB 3 — Insights
# ─────────────────────────────────────────────────────────────────────────────
with tab3:
    if not df.empty and df['duration_sec'].sum() > 0:
        st.subheader("🧠 Productivity Insights")

        # ── Coder Persona ─────────────────────────────────────────────────────
        df['hour'] = df['start_dt'].dt.hour
        morning   = df[(df['hour'] >= 6)  & (df['hour'] < 12)]['duration_sec'].sum()
        afternoon = df[(df['hour'] >= 12) & (df['hour'] < 18)]['duration_sec'].sum()
        evening   = df[(df['hour'] >= 18) & (df['hour'] < 22)]['duration_sec'].sum()
        night     = df[(df['hour'] >= 22) | (df['hour'] <  6)]['duration_sec'].sum()

        profile = {'Morning': morning, 'Afternoon': afternoon, 'Evening': evening, 'Night': night}
        max_period = max(profile, key=profile.get)

        if max_period == 'Night':
            st.success("🦉 **You're a Night Owl.** Your peak productivity is late at night.")
        elif max_period == 'Morning':
            st.success("🐦 **You're an Early Bird.** You get your best work done in the morning.")
        else:
            st.success(f"☀️ **You're an {max_period} Warrior.** You favor consistent work during the day.")

        st.divider()

        # ── Hourly Activity Polar Chart ───────────────────────────────────────
        st.subheader("🕐 Hourly Activity Pattern")
        _hour_polar = df.groupby(df['start_dt'].dt.hour)['duration_sec'].sum().reset_index()
        _hour_polar.columns = ['Hour', 'duration_sec']
        _all_hours_p = pd.DataFrame({'Hour': range(24)})
        _hour_polar = _all_hours_p.merge(_hour_polar, on='Hour', how='left').fillna(0)
        _hour_polar['Minutes'] = _hour_polar['duration_sec'] / 60
        _hour_polar['Hour_label'] = _hour_polar['Hour'].apply(lambda h: f"{int(h):02d}:00")

        fig_polar = px.bar_polar(
            _hour_polar, r='Minutes', theta='Hour_label',
            color='Minutes',
            color_continuous_scale='Blues',
            direction='clockwise',
            start_angle=90,
            labels={'Minutes': 'Minutes', 'Hour_label': 'Hour'},
        )
        fig_polar.update_layout(margin=dict(t=10), height=420)
        st.plotly_chart(fig_polar, use_container_width=True)
        st.caption("Clock-style chart showing when you code most. 12 o'clock = midnight. Longer spokes = more minutes coded at that hour. Rotate mentally to read like a clock.")

        st.divider()

        # ── Weekly Goal Progress ─────────────────────────────────────────────
        st.subheader("📅 This Week's Progress")
        _today_d  = date.today()
        _week_start = _today_d - timedelta(days=_today_d.weekday())
        _this_week_sec = df[df['date_only'] >= _week_start]['duration_sec'].sum()
        _wk_pct = min(_this_week_sec / weekly_goal_sec, 1.0) if weekly_goal_sec > 0 else 0.0
        _wk_remaining = max(weekly_goal_sec - _this_week_sec, 0)

        wcol1, wcol2, wcol3 = st.columns(3)
        wcol1.metric("This Week", fmt_duration(int(_this_week_sec)),
                     help="Total coding time from Monday to today this week.")
        wcol2.metric("Weekly Goal", fmt_duration(weekly_goal_sec),
                     help="Your target for the week. Change it in the sidebar under Goals.")
        wcol3.metric("Remaining", fmt_duration(int(_wk_remaining)) if _wk_remaining > 0 else "✅ Done!",
                     help="How much more you need to code to hit your weekly goal.")
        st.progress(_wk_pct, text=f"Weekly goal: {_wk_pct * 100:.0f}% complete")

        st.divider()

        # ── Context Switching Score ───────────────────────────────────────────
        st.subheader("🔀 Context Switching")
        _avg_sw, _sw_level = compute_context_switches(df)
        sw_col1, sw_col2 = st.columns(2)
        _sw_desc = {
            'Low':    '🟢 Deep focused work — you tend to stay on one project per day.',
            'Medium': '🟡 Moderate multitasking — you switch projects a few times a day.',
            'High':   '🔴 Frequent context switching — you jump between projects often, which can hurt deep focus.',
        }
        sw_col1.metric("Avg Switches / Day", f"{_avg_sw:.1f}",
                       help="How many times per coding day you switched from one project to another. Low = focused, High = fragmented.")
        sw_col2.metric("Intensity", _sw_level,
                       help="Low: <1 switch/day · Medium: 1–3 switches/day · High: >3 switches/day")
        st.caption(_sw_desc.get(_sw_level, ''))

        st.divider()

        # ── Top 3 Longest Deep Work Blocks ───────────────────────────────────
        st.subheader("🏋️ Top 3 Longest Deep Work Blocks")
        st.caption(f"A deep work block is a merged stretch of coding ≥ 15 min with no gap longer than {int(MERGE_GAP.total_seconds() // 60)} min between sessions.")
        _dw_blocks = get_deep_work_blocks(df)
        if _dw_blocks:
            for _rank, _blk in enumerate(_dw_blocks[:3], start=1):
                st.markdown(
                    f"**{_rank}.** `{_blk['project']}` — "
                    f"**{fmt_duration(int(_blk['duration_sec']))}** "
                    f"_(started {_blk['start_dt'].strftime('%Y-%m-%d %H:%M')})_"
                )
        else:
            st.caption("No deep work sessions (>15 min) found in the selected range.")

        st.divider()

        # ── Extended Session Depth by Project ────────────────────────────────
        st.markdown("#### ⏱️ Session Depth by Project")
        st.caption("Sorted by total time. Avg = mean session length. Median = typical session (not skewed by outliers). Max = longest single session. Total = all time combined.")
        _proj_stats = df.groupby('project')['duration_sec'].agg(
            mean='mean', median='median', max='max',
            count='count', total='sum',
        ).reset_index()
        _proj_stats = _proj_stats.sort_values('total', ascending=False)
        _proj_stats['Avg']     = _proj_stats['mean'].apply(lambda s: fmt_duration(int(s)))
        _proj_stats['Median']  = _proj_stats['median'].apply(lambda s: fmt_duration(int(s)))
        _proj_stats['Max']     = _proj_stats['max'].apply(lambda s: fmt_duration(int(s)))
        _proj_stats['Total']   = _proj_stats['total'].apply(lambda s: fmt_duration(int(s)))
        _proj_stats.rename(columns={'project': 'Project', 'count': 'Sessions'}, inplace=True)
        st.dataframe(
            _proj_stats[['Project', 'Sessions', 'Avg', 'Median', 'Max', 'Total']],
            use_container_width=True,
            hide_index=True,
        )

    else:
        st.info("Not enough data for insights yet.")


# ─────────────────────────────────────────────────────────────────────────────
# TAB 4 — Weekly Report
# ─────────────────────────────────────────────────────────────────────────────
with tab4:
    st.subheader("📅 Weekly Report")
    st.caption("One row per calendar week (Mon–Sun). Deep Work = merged focus blocks ≥ 15 min. Focus % = Deep Work ÷ Total. Best Day = day with most coding that week. Download as Markdown to paste into your notes or standup.")
    if not df.empty and df['duration_sec'].sum() > 0:
        _report_df, _report_md = build_weekly_report(df, weekly_goal_sec)

        if not _report_df.empty:
            st.dataframe(
                _report_df,
                use_container_width=True,
                hide_index=True,
            )

            st.download_button(
                label="📥 Download as Markdown",
                data=_report_md,
                file_name=f"devlog_weekly_report_{date.today()}.md",
                mime="text/markdown",
            )
        else:
            st.info("Not enough data for a weekly report yet.")
    else:
        st.info("No data available for the weekly report.")
