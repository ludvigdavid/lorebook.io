// Lorebook for iPhone: the Lorebook web app in a full-screen web view,
// with native saving (share sheet) and a status bar that follows the page's colours.
import { useRef, useState } from 'react';
import { ActivityIndicator, Linking, StyleSheet, Text, TouchableOpacity, View } from 'react-native';
import { StatusBar } from 'expo-status-bar';
import { SafeAreaProvider, SafeAreaView } from 'react-native-safe-area-context';
import { WebView } from 'react-native-webview';
import { File, Paths } from 'expo-file-system';
import * as Sharing from 'expo-sharing';
import * as WebBrowser from 'expo-web-browser';
import * as Linking2 from 'expo-linking';

// The app loads the hosted site, so every website update reaches the app at once.
const SITE = 'https://ludvigdavid.github.io/lorebook.io/';
const START = SITE + '?app=ios';

// Runs inside the page: tells the app which colour is at the top and bottom of the screen,
// so the notch and home-indicator areas match the page (light, sepia, dark or black).
const INJECT = `
(function(){
  // the page background, not buttons or cards that scroll past the edge: only elements nearly as wide as the screen count
  function bgAt(y){
    var el=document.elementFromPoint(innerWidth/2,y);
    while(el){var r=el.getBoundingClientRect(),c=getComputedStyle(el).backgroundColor;
      if(r.width>=innerWidth*0.9&&c&&c!=='transparent'&&!/rgba\\(.*,\\s*0\\)$/.test(c))return c;el=el.parentElement}
    return getComputedStyle(document.body).backgroundColor||'rgb(255,255,255)';
  }
  var last='';
  function send(){try{var m=JSON.stringify({type:'colors',top:bgAt(1),bottom:bgAt(innerHeight-2)});if(m!==last){last=m;window.ReactNativeWebView.postMessage(m)}}catch(e){}}
  setInterval(send,600);addEventListener('load',send);send();
})();
true;`;

const rgb = (c) => (c.match(/\d+(\.\d+)?/g) || ['255', '255', '255']).slice(0, 3).map(Number);
const isDark = (c) => { const [r, g, b] = rgb(c); return 0.299 * r + 0.587 * g + 0.114 * b < 140; };

function Lorebook() {
  const web = useRef(null);
  const [colors, setColors] = useState({ top: 'rgb(255,255,255)', bottom: 'rgb(255,255,255)' });
  const [failed, setFailed] = useState(false);

  async function save(name, data) {
    // Write the file the page wants to save, then open the share sheet (Save to Files, AirDrop, Mail…).
    const safe = String(name || 'lorebook-file').replace(/[\\/:*?"<>|]+/g, '').trim() || 'lorebook-file';
    const file = new File(Paths.cache, safe);
    try { if (file.exists) file.delete(); } catch (e) {}
    file.create();
    await file.write(String(data));
    if (await Sharing.isAvailableAsync()) await Sharing.shareAsync(file.uri, { UTI: 'public.data' });
  }

  function onMessage(e) {
    let m; try { m = JSON.parse(e.nativeEvent.data); } catch (err) { return; }
    if (m.type === 'colors') setColors({ top: m.top, bottom: m.bottom });
    // Google sign-in: Google won't allow it inside a web view, so it opens in Safari and the result comes back here.
    if (m.type === 'login') {
      const redirect = Linking2.createURL('auth');
      web.current?.injectJavaScript(`window.lorebookLoginStart(${JSON.stringify(redirect)});true;`);
    }
    if (m.type === 'openAuth') {
      WebBrowser.openAuthSessionAsync(m.url, m.redirect).then((r) => {
        if (r.type === 'success') web.current?.injectJavaScript(`window.lorebookLoginDone(${JSON.stringify(r.url)});true;`);
      });
    }
    if (m.type === 'save') save(m.name, m.data).then(
      () => web.current?.injectJavaScript(`window.lorebookSaved&&window.lorebookSaved(true);true;`),
      () => web.current?.injectJavaScript(`window.lorebookSaved&&window.lorebookSaved(false);true;`));
  }

  // Links to other sites (Wiktionary, Wikipedia, GitHub) open in Safari instead of inside the app.
  function onRequest(req) {
    const url = req.url || '';
    if (url.startsWith(SITE) || url.startsWith('about:') || url.startsWith('blob:') || url.startsWith('data:')) return true;
    if (/^https?:/.test(url) && req.navigationType === 'click') { Linking.openURL(url); return false; }
    return true;
  }

  if (failed) {
    return (
      <View style={[styles.center, { backgroundColor: '#16171c' }]}>
        <Text style={styles.title}>Lorebook needs the internet to start</Text>
        <Text style={styles.sub}>Check your connection and try again.</Text>
        <TouchableOpacity style={styles.btn} onPress={() => setFailed(false)}><Text style={styles.btnTx}>Try again</Text></TouchableOpacity>
      </View>
    );
  }

  return (
    <View style={{ flex: 1, backgroundColor: colors.bottom }}>
      <StatusBar style={isDark(colors.top) ? 'light' : 'dark'} />
      <SafeAreaView edges={['top']} style={{ backgroundColor: colors.top }} />
      <SafeAreaView edges={['bottom', 'left', 'right']} style={{ flex: 1, backgroundColor: colors.bottom }}>
        <WebView
          ref={web}
          source={{ uri: START }}
          style={{ flex: 1, backgroundColor: colors.top }}
          originWhitelist={['*']}
          injectedJavaScript={INJECT}
          onMessage={onMessage}
          onShouldStartLoadWithRequest={onRequest}
          javaScriptEnabled
          domStorageEnabled
          allowsInlineMediaPlayback
          allowsBackForwardNavigationGestures={false}
          bounces={false}
          overScrollMode="never"
          textInteractionEnabled
          pullToRefreshEnabled={false}
          setSupportMultipleWindows={false}
          startInLoadingState
          renderLoading={() => <View style={[styles.center, StyleSheet.absoluteFill, { backgroundColor: '#fff' }]}><ActivityIndicator /></View>}
          onError={() => setFailed(true)}
          onContentProcessDidTerminate={() => web.current?.reload()}
        />
      </SafeAreaView>
    </View>
  );
}

export default function App() {
  return <SafeAreaProvider><Lorebook /></SafeAreaProvider>;
}

const styles = StyleSheet.create({
  center: { flex: 1, alignItems: 'center', justifyContent: 'center', padding: 24 },
  title: { color: '#e7e5ec', fontSize: 18, fontWeight: '600', textAlign: 'center' },
  sub: { color: '#9a98a6', fontSize: 15, marginTop: 8, textAlign: 'center' },
  btn: { marginTop: 20, backgroundColor: '#d6334a', paddingHorizontal: 22, paddingVertical: 12, borderRadius: 12 },
  btnTx: { color: '#fff', fontSize: 16, fontWeight: '600' },
});
