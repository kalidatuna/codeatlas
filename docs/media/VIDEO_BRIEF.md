# CodeAtlas video brief

Vertical 9:16, 30–40 seconds, silent screen recordings + voice-over + big captions. Every asset below is in this folder; direct links use `https://kutyfuty.github.io/codeatlas/media/<file>`.

## The story in one sentence

**TR:** "146 bin satırlık oyun siteme kendi yazdığım aracı çalıştırdım: 1.220 uyarıdan 3 gerçek ölü fonksiyon kaldı, ve artık Claude Code bitirmeden önce kendi kodunu kontrol ediyor."
**EN:** "I ran my own tool on my 146,000-line game site: 1,220 warnings became 3 truly dead functions, and now Claude Code checks its own edits before it says done."

## Shot list (≈35 s)

| # | Time | Visual (asset) | On-screen text | Voice-over TR | Voice-over EN |
|---|---|---|---|---|---|
| 1 | 0–3 s | `before-after-tr-1080x1920.png` (EN: `before-after-en-…`), slow zoom on "1.220" | **1.220 → 3** | "146 bin satırlık oyun sitemde ölü kod aradım." | "I hunted dead code in my 146,000-line game site." |
| 2 | 3–8 s | `terminal-scan-mezarcafe-1080x1920.png`, scroll top → bottom | 457 dosya · 4 saniye | "Tek komut: dört saniyede 457 dosya, 5.402 çağrı." | "One command: 457 files, 5,402 calls, four seconds." |
| 3 | 8–18 s | `codeatlas-demo-vertical-1080x1920.mp4` (0–10 s) | Bu fonksiyonu değiştirirsen ne bozulur? | "Bir fonksiyona dokunmadan önce, neyin bozulacağını görüyorum: 40 yer, risk kritik." | "Before I touch a function I see what breaks: 40 callers, risk critical." |
| 4 | 18–24 s | `terminal-ci-new-cycle-1080x1920.png` | Döngü eklersen CI durur | "Biri döngüsel bağımlılık eklerse CI o PR'ı durduruyor. Eski borç ise engel olmuyor." | "If a PR adds a circular dependency, CI stops it, without blocking on old debt." |
| 5 | 24–30 s | `xray-mezarcafe-story.png` → `xray-twinely-story.png` → `xray-mezarbot-story.png` (1.5 s each) | Kendi projelerimin röntgeni | "Kendi üç projemin röntgenini çektim." | "Here's the X-ray of my three projects." |
| 6 | 30–35 s | `codeatlas-demo-vertical-1080x1920.mp4` (12–21 s) + text overlay | **pip install codeatlas-viz** · ücretsiz, açık kaynak | "Ücretsiz ve açık kaynak. Bağlantı profilde." | "Free and open source. Link in bio." |

Music: calm electronic / lo-fi, 90–110 BPM, a beat drop on shot 3 when the graph turns red.

## Captions and hashtags

**TR:** `Kendi yazdığım araçla 146 bin satırlık sitemi taradım 👀 1.220 uyarı → 3 gerçek ölü kod. Ücretsiz & açık kaynak: CodeAtlas` · `#yazılım #python #kodlama #yapayzeka #claudecode #açıkkaynak #developer`
**EN:** `I X-rayed my 146k-line game site with my own open-source tool. 1,220 warnings → 3 truly dead functions. #coding #python #opensource #claudecode #devtools #programming`

## Prompts for an AI video tool

**TR (kopyala-yapıştır):**

```
Dikey (1080x1920), 35 saniyelik bir tanıtım videosu hazırla. Konu: CodeAtlas, tek geliştiricinin yaptığı ücretsiz ve açık kaynak bir kod analiz aracı.
Kaynaklar:
- Depo ve açıklama: https://github.com/kutyfuty/codeatlas (README'deki "Real-world results" bölümü)
- Görseller ve ekran kayıtları: https://kutyfuty.github.io/codeatlas/media/ (dosya listesi: https://github.com/kutyfuty/codeatlas/tree/main/docs/media)
- Senaryo: https://github.com/kutyfuty/codeatlas/blob/main/docs/media/VIDEO_BRIEF.md (Shot list tablosu, TR seslendirme sütunu)
Kurallar: yalnızca bu gerçek görselleri ve kayıtları kullan, sahte arayüz üretme. İlk 3 saniyede "1.220 → 3" görseli. Büyük, kalın, ortalanmış Türkçe altyazılar. Sakin elektronik müzik, grafik kırmızıya döndüğünde vurgu. Son karede "pip install codeatlas-viz" ve "ücretsiz, açık kaynak".
```

**EN:**

```
Make a 35-second vertical (1080x1920) video about CodeAtlas, a free open-source code analysis tool made by one developer.
Sources:
- Repo and description: https://github.com/kutyfuty/codeatlas (see "Real-world results" in the README)
- Images and screen recordings: https://kutyfuty.github.io/codeatlas/media/ (file list: https://github.com/kutyfuty/codeatlas/tree/main/docs/media)
- Script: https://github.com/kutyfuty/codeatlas/blob/main/docs/media/VIDEO_BRIEF.md (shot list, EN voice-over column)
Rules: use only these real images and recordings, never invent UI. Open with the "1,220 → 3" frame in the first 3 seconds. Big bold centred captions. Calm electronic music with a hit when the graph turns red. End card: "pip install codeatlas-viz" and "free and open source".
```

## Other angles that work

1. **"Claude Code checks its own work"**: screen-record Claude Code calling `check_changes` and fixing a cycle it introduced (record on your machine; it needs your Claude Code session).
2. **"X-ray your favourite repo"**: run `codeatlas export . --format story` on famous projects (Flask, FastAPI, Django…) and show one card per second.
3. **"Tek kişilik geliştirici, 30 bin yıldızlı araçlara karşı"** / **"Solo dev vs. 30k-star tools"**: honest comparison from the README's "How it compares" table.
