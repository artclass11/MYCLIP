import React, { useEffect, useMemo, useState } from "react";
import {
  ActivityIndicator, KeyboardAvoidingView, Linking, Platform, Pressable,
  ScrollView, StatusBar, StyleSheet, Text, TextInput, View,
} from "react-native";

const DEFAULT_API_BASE = Platform.OS === "android" ? "http://10.0.2.2:8000" : "http://127.0.0.1:8000";
const API_BASE = (process.env.EXPO_PUBLIC_API_URL || DEFAULT_API_BASE).replace(/\/+$/, "");
type MediaType = "podcast" | "sports" | "music" | "other";
type Clip = { title: string; duration_seconds: number; start_seconds: number; url: string; render_engine?: string };
type Job = { job_id: string; status: string; progress: number; message?: string; clips?: Clip[]; error?: string | null };
const LIME = "#C9FF5D";
const CATEGORIES: { id: MediaType; title: string; note: string }[] = [
  { id: "podcast", title: "Podcast", note: "Speech & hooks" },
  { id: "sports", title: "Sports", note: "Action moments" },
  { id: "music", title: "Music", note: "Energy & peaks" },
  { id: "other", title: "Other", note: "Smart highlights" },
];

async function readResponse(response: Response) {
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || data.error || `Request failed (${response.status})`);
  return data;
}

export default function App() {
  const [sourceUrl, setSourceUrl] = useState("");
  const [mediaType, setMediaType] = useState<MediaType>("podcast");
  const [clipCount, setClipCount] = useState(3);
  const [clipDuration, setClipDuration] = useState(30);
  const [captions, setCaptions] = useState(true);
  const [rightsConfirmed, setRightsConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [activeJob, setActiveJob] = useState<Job | null>(null);
  const [apiOnline, setApiOnline] = useState<boolean | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let mounted = true;
    fetch(`${API_BASE}/health`).then(async response => { const health = await response.json(); return response.ok && health.ok === true; }).then(ok => { if (mounted) setApiOnline(ok); })
      .catch(() => { if (mounted) setApiOnline(false); });
    return () => { mounted = false; };
  }, []);

  useEffect(() => {
    if (!activeJob?.job_id || ["completed", "failed"].includes(activeJob.status)) return;
    let mounted = true;
    const poll = async () => {
      try {
        const response = await fetch(`${API_BASE}/v1/jobs/${activeJob.job_id}`);
        const data = await readResponse(response);
        if (mounted) setActiveJob(data);
      } catch (e) {
        if (mounted) setError(e instanceof Error ? e.message : "Could not refresh job status.");
      }
    };
    const timer = setInterval(poll, 2400);
    poll();
    return () => { mounted = false; clearInterval(timer); };
  }, [activeJob?.job_id, activeJob?.status]);

  const completedClips = useMemo(() => activeJob?.clips || [], [activeJob]);

  const createClips = async () => {
    setError("");
    if (!/^https?:\/\//i.test(sourceUrl.trim())) { setError("Paste a valid http or https video link first."); return; }
    if (!rightsConfirmed) { setError("Confirm you own this content or have permission to edit and publish it."); return; }
    setBusy(true);
    setActiveJob(null);
    try {
      const response = await fetch(`${API_BASE}/v1/jobs`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          source_url: sourceUrl.trim(), media_type: mediaType, clip_count: clipCount,
          clip_duration: clipDuration, aspect_ratio: "9:16", captions, rights_confirmed: rightsConfirmed,
        }),
      });
      const data = await readResponse(response);
      setActiveJob({ job_id: data.job_id, status: data.status || "queued", progress: data.progress || 0, message: data.message });
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not create the clip job.");
    } finally { setBusy(false); }
  };

  const openClip = (path: string) => {
    const url = path.startsWith("http") ? path : `${API_BASE}${path.startsWith("/") ? "" : "/"}${path}`;
    Linking.openURL(url).catch(() => setError("Unable to open this clip on your device."));
  };
  const reset = () => { setActiveJob(null); setError(""); };
  const isRunning = !!activeJob && !["completed", "failed"].includes(activeJob.status);

  return (
    <KeyboardAvoidingView style={styles.screen} behavior={Platform.OS === "ios" ? "padding" : undefined}>
      <StatusBar barStyle="light-content" />
      <ScrollView contentContainerStyle={styles.content} keyboardShouldPersistTaps="handled">
        <View style={styles.topBar}>
          <View style={styles.brandLockup}>
            <View style={styles.brandMark}><Text style={styles.brandMarkText}>M</Text></View>
            <View><Text style={styles.brand}>MYCLIP</Text><Text style={styles.brandSub}>THE MOMENT ENGINE</Text></View>
          </View>
          <View style={styles.connection}>
            <View style={[styles.connectionDot, { backgroundColor: apiOnline ? LIME : apiOnline === false ? "#E06D64" : "#777" }]} />
            <Text style={styles.connectionText}>{apiOnline ? "READY" : apiOnline === false ? "OFFLINE" : "CHECKING"}</Text>
          </View>
        </View>

        <View style={styles.hero}>
          <Text style={styles.eyebrow}>ONE LINK. BETTER MOMENTS.</Text>
          <Text style={styles.headline}>Make every{"\n"}second <Text style={styles.headlineAccent}>count.</Text></Text>
          <Text style={styles.subhead}>Turn long videos into sharp, vertical clips made for Reels and Shorts.</Text>
        </View>

        <View style={styles.sectionHeader}><Text style={styles.sectionIndex}>01</Text><Text style={styles.sectionTitle}>SOURCE VIDEO</Text><Text style={styles.sectionMeta}>PASTE A LINK</Text></View>
        <View style={styles.inputCard}>
          <Text style={styles.inputLabel}>VIDEO URL</Text>
          <TextInput value={sourceUrl} onChangeText={setSourceUrl} placeholder="Paste your podcast, match or music link"
            placeholderTextColor="#777B73" autoCapitalize="none" autoCorrect={false} keyboardType="url"
            returnKeyType="done" style={styles.urlInput} multiline />
          <View style={styles.inputFooter}>
            <Text style={styles.inputHint}>Supported sources depend on yt-dlp availability.</Text>
            <Text style={styles.secureText}>HTTP / HTTPS</Text>
          </View>
        </View>

        <View style={styles.sectionHeader}><Text style={styles.sectionIndex}>02</Text><Text style={styles.sectionTitle}>CONTENT TYPE</Text><Text style={styles.sectionMeta}>SMART DETECTION</Text></View>
        <View style={styles.categoryGrid}>
          {CATEGORIES.map(item => {
            const selected = mediaType === item.id;
            return <Pressable key={item.id} onPress={() => setMediaType(item.id)} style={[styles.categoryCard, selected && styles.categorySelected]}>
              <View style={styles.categoryTop}><Text style={[styles.categoryName, selected && styles.selectedText]}>{item.title}</Text>
                <View style={[styles.radioOuter, selected && styles.radioOuterSelected]}>{selected ? <View style={styles.radioInner} /> : null}</View>
              </View>
              <Text style={styles.categoryNote}>{item.note}</Text>
            </Pressable>;
          })}
        </View>

        <View style={styles.sectionHeader}><Text style={styles.sectionIndex}>03</Text><Text style={styles.sectionTitle}>CLIP SETTINGS</Text><Text style={styles.sectionMeta}>AUTO EDIT</Text></View>
        <View style={styles.settingsCard}>
          <View style={styles.settingBlock}>
            <View><Text style={styles.settingTitle}>NUMBER OF CLIPS</Text><Text style={styles.settingDescription}>Distinct moments from your source</Text></View>
            <View style={styles.optionRow}>{[2, 3, 5].map(n => <Pressable key={n} onPress={() => setClipCount(n)} style={[styles.optionPill, clipCount === n && styles.optionPillActive]}>
              <Text style={[styles.optionText, clipCount === n && styles.optionTextActive]}>{n}</Text></Pressable>)}</View>
          </View>
          <View style={styles.hairline} />
          <View style={styles.settingBlock}>
            <View><Text style={styles.settingTitle}>CLIP LENGTH</Text><Text style={styles.settingDescription}>Seconds per highlight</Text></View>
            <View style={styles.optionRow}>{[20, 30, 45, 60].map(n => <Pressable key={n} onPress={() => setClipDuration(n)} style={[styles.optionPill, clipDuration === n && styles.optionPillActive]}>
              <Text style={[styles.optionText, clipDuration === n && styles.optionTextActive]}>{n}s</Text></Pressable>)}</View>
          </View>
          <View style={styles.hairline} />
          <Pressable onPress={() => setCaptions(!captions)} style={styles.toggleRow}>
            <View><Text style={styles.settingTitle}>SMART CAPTIONS</Text><Text style={styles.settingDescription}>Burned-in subtitles when speech is detected</Text></View>
            <View style={[styles.toggle, captions && styles.toggleOn]}><View style={[styles.toggleKnob, captions && styles.toggleKnobOn]} /></View>
          </Pressable>
        </View>

        <Pressable onPress={() => setRightsConfirmed(!rightsConfirmed)} style={styles.rightsRow}>
          <View style={[styles.checkbox, rightsConfirmed && styles.checkboxOn]}>{rightsConfirmed ? <Text style={styles.checkmark}>✓</Text> : null}</View>
          <Text style={styles.rightsText}>I own this content or have permission to download, edit and publish it.</Text>
        </Pressable>

        {error ? <View style={styles.errorBox}><Text style={styles.errorText}>{error}</Text></View> : null}
        <Pressable onPress={createClips} disabled={busy || isRunning}
          style={({ pressed }) => [styles.createButton, (busy || isRunning) && styles.createButtonDisabled, pressed && styles.createPressed]}>
          {busy ? <ActivityIndicator color="#10120B" /> : <Text style={styles.createArrow}>↗</Text>}
          <Text style={styles.createText}>{busy ? "ADDING TO QUEUE" : isRunning ? "RENDER IN PROGRESS" : `CREATE ${clipCount} CLIPS`}</Text>
        </Pressable>
        <Text style={styles.formatNote}>VERTICAL 9:16  ·  1080P  ·  60 FPS  ·  MP4</Text>

        {activeJob ? <View style={styles.jobCard}>
          <View style={styles.jobHeader}><View><Text style={styles.jobEyebrow}>YOUR RENDER</Text>
            <Text style={styles.jobTitle}>{activeJob.status === "completed" ? "Clips are ready." : activeJob.status === "failed" ? "Render stopped." : "Finding the moments."}</Text>
          </View><Text style={styles.jobPercent}>{Math.max(0, Math.min(100, activeJob.progress || 0))}%</Text></View>
          <View style={styles.progressTrack}><View style={[styles.progressFill, { width: `${Math.max(0, Math.min(100, activeJob.progress || 0))}%` }]} /></View>
          <Text style={styles.jobMessage}>{activeJob.message || activeJob.status}</Text>
          {activeJob.status === "failed" && activeJob.error ? <Text style={styles.errorText}>{activeJob.error}</Text> : null}
          {completedClips.map((clip, index) => <View key={clip.url} style={styles.clipRow}>
            <View style={styles.clipNumber}><Text style={styles.clipNumberText}>{String(index + 1).padStart(2, "0")}</Text></View>
            <View style={styles.clipInfo}><Text style={styles.clipTitle}>{clip.title || `Highlight ${index + 1}`}</Text>
              <Text style={styles.clipMeta}>{Math.round(clip.duration_seconds)} SEC  ·  {clip.render_engine || "FFMPEG"}</Text></View>
            <Pressable style={styles.openButton} onPress={() => openClip(clip.url)}><Text style={styles.openButtonText}>OPEN ↗</Text></Pressable>
          </View>)}
          {["completed", "failed"].includes(activeJob.status) ? <Pressable onPress={reset} style={styles.newJobButton}><Text style={styles.newJobText}>+ CREATE ANOTHER</Text></Pressable> : null}
        </View> : null}

        <View style={styles.footer}>
          <Text style={styles.footerBrand}>MYCLIP</Text><Text style={styles.footerText}>MADE FOR THE MOMENTS WORTH SHARING.</Text>
          <Text style={styles.legalText}>Use only content you have rights to process and republish. Platform rules and music licences still apply.</Text>
        </View>
      </ScrollView>
    </KeyboardAvoidingView>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: "#090A09" }, content: { paddingHorizontal: 22, paddingTop: 18, paddingBottom: 48 },
  topBar: { flexDirection: "row", alignItems: "center", justifyContent: "space-between", marginBottom: 42 },
  brandLockup: { flexDirection: "row", alignItems: "center", gap: 10 }, brandMark: { width: 38, height: 38, borderRadius: 12, backgroundColor: LIME, alignItems: "center", justifyContent: "center" },
  brandMarkText: { color: "#0A0B08", fontSize: 23, fontWeight: "900" }, brand: { color: "#F7F8F4", fontSize: 16, fontWeight: "900", letterSpacing: 2.2 },
  brandSub: { color: "#7C8176", fontSize: 8, letterSpacing: 1.7, marginTop: 3, fontWeight: "700" },
  connection: { flexDirection: "row", alignItems: "center", gap: 7, paddingHorizontal: 10, paddingVertical: 7, borderRadius: 30, borderWidth: 1, borderColor: "#292D27" },
  connectionDot: { width: 6, height: 6, borderRadius: 6 }, connectionText: { color: "#A7ADA0", fontSize: 9, letterSpacing: 1.3, fontWeight: "800" },
  hero: { marginBottom: 34 }, eyebrow: { color: LIME, fontSize: 10, letterSpacing: 2.4, fontWeight: "900", marginBottom: 15 },
  headline: { color: "#F5F6F2", fontSize: 48, lineHeight: 51, letterSpacing: -2.2, fontWeight: "900" }, headlineAccent: { color: LIME },
  subhead: { color: "#989D93", fontSize: 14, lineHeight: 21, maxWidth: 300, marginTop: 16 },
  sectionHeader: { flexDirection: "row", alignItems: "center", gap: 10, marginBottom: 13, marginTop: 14 },
  sectionIndex: { color: LIME, fontSize: 10, fontWeight: "900" }, sectionTitle: { color: "#E6E9E1", fontSize: 10, letterSpacing: 1.5, fontWeight: "900", flex: 1 },
  sectionMeta: { color: "#656B62", fontSize: 8, letterSpacing: 1.1, fontWeight: "800" },
  inputCard: { backgroundColor: "#111410", borderRadius: 15, borderWidth: 1, borderColor: "#242921", padding: 16 },
  inputLabel: { color: "#7F8779", fontSize: 9, fontWeight: "900", letterSpacing: 1.4, marginBottom: 10 },
  urlInput: { color: "#F3F5EF", fontSize: 15, lineHeight: 22, minHeight: 56, textAlignVertical: "top" },
  inputFooter: { flexDirection: "row", justifyContent: "space-between", alignItems: "center", borderTopWidth: 1, borderTopColor: "#242921", paddingTop: 11, marginTop: 9 },
  inputHint: { color: "#72786E", fontSize: 9, flex: 1, marginRight: 8 }, secureText: { color: LIME, fontSize: 8, fontWeight: "900", letterSpacing: 1.1 },
  categoryGrid: { flexDirection: "row", flexWrap: "wrap", gap: 9 }, categoryCard: { width: "48%", minHeight: 79, backgroundColor: "#111410", borderRadius: 13, borderWidth: 1, borderColor: "#242921", padding: 13 },
  categorySelected: { borderColor: LIME, backgroundColor: "#171D11" }, categoryTop: { flexDirection: "row", alignItems: "center", justifyContent: "space-between" },
  categoryName: { color: "#E4E7DE", fontSize: 13, fontWeight: "800" }, selectedText: { color: LIME }, categoryNote: { color: "#797F74", fontSize: 10, marginTop: 9 },
  radioOuter: { width: 15, height: 15, borderRadius: 8, borderWidth: 1, borderColor: "#555C50", alignItems: "center", justifyContent: "center" },
  radioOuterSelected: { borderColor: LIME }, radioInner: { width: 7, height: 7, borderRadius: 4, backgroundColor: LIME },
  settingsCard: { backgroundColor: "#111410", borderRadius: 15, borderWidth: 1, borderColor: "#242921", paddingHorizontal: 15 },
  settingBlock: { paddingVertical: 16, gap: 12 }, settingTitle: { color: "#E4E7DE", fontSize: 10, fontWeight: "900", letterSpacing: 1.1 },
  settingDescription: { color: "#777E73", fontSize: 10, marginTop: 5 }, optionRow: { flexDirection: "row", gap: 8 },
  optionPill: { minWidth: 47, paddingHorizontal: 13, height: 34, alignItems: "center", justifyContent: "center", backgroundColor: "#1A1E18", borderRadius: 9, borderWidth: 1, borderColor: "#2A3026" },
  optionPillActive: { backgroundColor: LIME, borderColor: LIME }, optionText: { color: "#B2B8AC", fontSize: 11, fontWeight: "800" }, optionTextActive: { color: "#12150D" },
  hairline: { height: 1, backgroundColor: "#252A22" }, toggleRow: { paddingVertical: 16, flexDirection: "row", alignItems: "center", justifyContent: "space-between" },
  toggle: { width: 42, height: 24, borderRadius: 20, backgroundColor: "#30352D", padding: 3, justifyContent: "center" }, toggleOn: { backgroundColor: "#657C36" },
  toggleKnob: { width: 18, height: 18, borderRadius: 10, backgroundColor: "#AFB5AA" }, toggleKnobOn: { alignSelf: "flex-end", backgroundColor: LIME },
  rightsRow: { flexDirection: "row", alignItems: "center", gap: 10, marginTop: 18, marginBottom: 16 },
  checkbox: { width: 19, height: 19, borderRadius: 5, borderWidth: 1, borderColor: "#596050", alignItems: "center", justifyContent: "center" },
  checkboxOn: { backgroundColor: LIME, borderColor: LIME }, checkmark: { color: "#11150B", fontSize: 13, fontWeight: "900", lineHeight: 16 },
  rightsText: { color: "#93998E", fontSize: 10, lineHeight: 15, flex: 1 }, errorBox: { backgroundColor: "#2B1716", borderWidth: 1, borderColor: "#6B302C", borderRadius: 10, padding: 12, marginBottom: 12 },
  errorText: { color: "#F1A29A", fontSize: 11, lineHeight: 16 }, createButton: { flexDirection: "row", justifyContent: "center", alignItems: "center", gap: 13, borderRadius: 13, backgroundColor: LIME, height: 58, marginTop: 3 },
  createButtonDisabled: { opacity: 0.62 }, createPressed: { transform: [{ scale: 0.99 }] }, createArrow: { fontSize: 21, color: "#12150D", fontWeight: "900" },
  createText: { color: "#11140D", fontSize: 11, fontWeight: "900", letterSpacing: 1.7 }, formatNote: { color: "#6D7469", textAlign: "center", fontSize: 8, letterSpacing: 1.3, fontWeight: "800", marginTop: 13 },
  jobCard: { backgroundColor: "#111410", borderWidth: 1, borderColor: "#2E3827", borderRadius: 16, padding: 16, marginTop: 28 },
  jobHeader: { flexDirection: "row", justifyContent: "space-between", alignItems: "flex-end" }, jobEyebrow: { color: LIME, fontSize: 9, letterSpacing: 1.5, fontWeight: "900" },
  jobTitle: { color: "#F2F4EE", fontSize: 20, fontWeight: "900", marginTop: 7 }, jobPercent: { color: LIME, fontSize: 16, fontWeight: "900" },
  progressTrack: { height: 6, borderRadius: 6, backgroundColor: "#30362B", overflow: "hidden", marginTop: 17 }, progressFill: { height: 6, borderRadius: 6, backgroundColor: LIME },
  jobMessage: { color: "#9BA294", fontSize: 10, marginTop: 10, marginBottom: 8 }, clipRow: { flexDirection: "row", alignItems: "center", paddingVertical: 13, borderTopWidth: 1, borderTopColor: "#282E25", gap: 10 },
  clipNumber: { width: 34, height: 36, borderRadius: 9, backgroundColor: "#20281A", alignItems: "center", justifyContent: "center" }, clipNumberText: { color: LIME, fontWeight: "900", fontSize: 10 },
  clipInfo: { flex: 1 }, clipTitle: { color: "#E8EBE3", fontSize: 12, fontWeight: "800" }, clipMeta: { color: "#7D8577", fontSize: 8, marginTop: 5, letterSpacing: 0.8 },
  openButton: { backgroundColor: LIME, borderRadius: 8, paddingHorizontal: 11, paddingVertical: 9 }, openButtonText: { color: "#11150B", fontWeight: "900", fontSize: 8, letterSpacing: 0.7 },
  newJobButton: { borderTopWidth: 1, borderTopColor: "#282E25", paddingTop: 14, marginTop: 3, alignItems: "center" }, newJobText: { color: LIME, fontSize: 9, fontWeight: "900", letterSpacing: 1.2 },
  footer: { borderTopWidth: 1, borderColor: "#242921", marginTop: 46, paddingTop: 20, alignItems: "center" }, footerBrand: { color: "#DCE2D3", fontWeight: "900", fontSize: 11, letterSpacing: 2.6 },
  footerText: { color: "#70776B", fontSize: 8, fontWeight: "800", letterSpacing: 1.2, marginTop: 7 }, legalText: { color: "#596055", fontSize: 9, lineHeight: 14, textAlign: "center", marginTop: 13, maxWidth: 300 },
});