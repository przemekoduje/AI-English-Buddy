#!/usr/bin/env python3
"""
Patch viewport meta tag AND inject JS pinch-zoom blocker in all
Expo Web exported HTML files.

iOS Safari 10+ ignores user-scalable=no in the viewport meta,
so we also need a JavaScript gesture blocker.

Run after: npx expo export --platform web
"""
import os
import glob
import re
import time

DIST_DIR = os.path.join(os.path.dirname(__file__), '..', 'dist')

OLD_VIEWPORT = 'width=device-width, initial-scale=1, shrink-to-fit=no'
NEW_VIEWPORT = 'width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no, shrink-to-fit=no'

# Google Consent Mode v2 + GA4 (G-CYMHM5EYVS) + GTM (GTM-WTVVCPG3) for Expo Web
GTM_SNIPPET = '''<!-- Google Consent Mode v2 + Google Tag Manager (GTM-WTVVCPG3) -->
<script>
  (function() {
    var host = window.location.hostname || '';
    var isProd = /(^|\\.)przemokoduje\\.com$/i.test(host);
    var domainPart = isProd ? '; Domain=.przemokoduje.com; Secure' : '';
    try {
      var params = new URLSearchParams(window.location.search);
      var flag = params.get('internal_user');
      if (flag === '1' || flag === 'true') {
        document.cookie = 'pk_internal_user=1; Path=/; Max-Age=63072000; SameSite=Lax' + domainPart;
        if (window.localStorage) localStorage.setItem('przemokoduje_internal_user', '1');
      } else if (flag === '0' || flag === 'false') {
        document.cookie = 'pk_internal_user=; Path=/; Max-Age=0; SameSite=Lax';
        if (isProd) document.cookie = 'pk_internal_user=; Path=/; Max-Age=0; SameSite=Lax; Domain=.przemokoduje.com; Secure';
        if (window.localStorage) localStorage.removeItem('przemokoduje_internal_user');
      }
    } catch (e) {}

    var isInternal = /^(localhost|127\\.0\\.0\\.1)$/i.test(host);
    try {
      if (/(?:^|;\\s*)pk_internal_user=1(?:;|$)/.test(document.cookie)) isInternal = true;
      if (/(?:^|;\\s*)pk_admin_ui=1(?:;|$)/.test(document.cookie)) isInternal = true;
      if (window.localStorage && localStorage.getItem('przemokoduje_internal_user') === '1') isInternal = true;
    } catch (e) {}

    window.__PK_INTERNAL_USER__ = isInternal;
    if (isInternal) {
      window['ga-disable-G-CYMHM5EYVS'] = true;
      return;
    }

    window.dataLayer = window.dataLayer || [];
    window.gtag = function(){ window.dataLayer.push(arguments); };
    var consent = null;
    try {
      var m = document.cookie.match(/(?:^|;\\s*)pk_cookie_consent=(all|essential)/);
      if (m) consent = m[1];
    } catch (e) {}
    if (!consent) {
      try {
        var ls = window.localStorage && localStorage.getItem('przemokoduje_cookie_consent_v2');
        if (ls === 'all' || ls === 'essential') consent = ls;
      } catch (e) {}
    }
    var granted = consent === 'all' ? 'granted' : 'denied';
    window.gtag('consent', 'default', {
      analytics_storage: granted,
      ad_storage: 'denied',
      ad_user_data: 'denied',
      ad_personalization: 'denied',
      functionality_storage: 'granted',
      security_storage: 'granted',
      wait_for_update: 500
    });
    window.dataLayer.push({ 'gtm.start': new Date().getTime(), event: 'gtm.js', app_name: 'speakling_mobile' });
    window.gtag('js', new Date());
    window.gtag('config', 'G-CYMHM5EYVS', { cookie_domain: 'auto', app_name: 'speakling_mobile' });

    var s1 = document.createElement('script');
    s1.async = true;
    s1.src = 'https://www.googletagmanager.com/gtag/js?id=G-CYMHM5EYVS';
    document.head.appendChild(s1);

    var s2 = document.createElement('script');
    s2.async = true;
    s2.src = 'https://www.googletagmanager.com/gtm.js?id=GTM-WTVVCPG3';
    document.head.appendChild(s2);
  })();
</script>
<!-- END GTM-WTVVCPG3 -->
'''

# JS injected right before </head> — blocks pinch-zoom on iOS Safari AND redirects desktop resize to desktop version
PINCH_ZOOM_BLOCKER = '''<script>
// Disable pinch-zoom on iOS Safari (ignores user-scalable=no since iOS 10)
document.addEventListener('gesturestart', function(e) { e.preventDefault(); }, { passive: false });
document.addEventListener('gesturechange', function(e) { e.preventDefault(); }, { passive: false });
document.addEventListener('gestureend', function(e) { e.preventDefault(); }, { passive: false });
document.addEventListener('touchmove', function(e) {
  if (e.touches.length > 1) { e.preventDefault(); }
}, { passive: false });

// Dynamic redirect back to desktop version when resizing above mobile width on desktop browser
(function() {
  var isRedirecting = false;
  var resizeTimer = null;

  function checkDesktopRedirect() {
    if (isRedirecting) return;
    try {
      var isPhoneDevice = /Mobi|Android.*Mobile|iPhone|iPod/i.test(navigator.userAgent) || 
                          (window.screen && Math.min(window.screen.width, window.screen.height) <= 500);
      
      if (!isPhoneDevice && window.innerWidth >= 768) {
        var path = window.location.pathname;
        if (path.startsWith('/speakling/mobile') || path.startsWith('/mobile')) {
          isRedirecting = true;
          var searchParams = new URLSearchParams(window.location.search);
          searchParams.delete('cb');
          searchParams.set('cb', String(Date.now()));
          var query = searchParams.toString();
          var queryStr = query ? ('?' + query) : '';
          var target = window.location.origin + '/speakling' + queryStr + window.location.hash;
          window.location.replace(target);
        }
      }
    } catch (e) {
      console.error('Desktop redirect check failed:', e);
    }
  }

  checkDesktopRedirect();

  window.addEventListener('resize', function() {
    clearTimeout(resizeTimer);
    if (window.innerWidth >= 768) {
      resizeTimer = setTimeout(checkDesktopRedirect, 80);
    }
  });
})();
</script>'''

html_files = list(set(
    glob.glob(os.path.join(DIST_DIR, '**', '*.html'), recursive=True) +
    glob.glob(os.path.join(DIST_DIR, '*.html'))
))

patched = 0
for path in html_files:
    with open(path, 'r', encoding='utf-8') as f:
        content = f.read()

    changed = False

    # 1. Fix viewport meta
    if OLD_VIEWPORT in content:
        content = content.replace(OLD_VIEWPORT, NEW_VIEWPORT)
        changed = True

    # 2. Inject/refresh GA4 + GTM + Consent Mode v2 & JS blocker before </head>
    if '<!-- Google Consent Mode v2 + Google Tag Manager (GTM-WTVVCPG3) -->' in content:
        content = re.sub(
            r'<!-- Google Consent Mode v2 \+ Google Tag Manager \(GTM-WTVVCPG3\) -->.*?(?:<!-- END GTM-WTVVCPG3 -->|<script async src="https://www\.googletagmanager\.com/gtm\.js\?id=GTM-WTVVCPG3"></script>)\n?',
            lambda _: GTM_SNIPPET,
            content,
            flags=re.DOTALL,
        )
        changed = True
    elif 'GTM-WTVVCPG3' not in content and '<head>' in content:
        content = content.replace('<head>', '<head>\n' + GTM_SNIPPET, 1)
        changed = True
    if '// Disable pinch-zoom on iOS Safari' in content:
        content = re.sub(r'<script>\s*// Disable pinch-zoom on iOS Safari.*?</script>', PINCH_ZOOM_BLOCKER, content, flags=re.DOTALL)
        changed = True
    elif PINCH_ZOOM_BLOCKER.strip() not in content and '</head>' in content:
        content = content.replace('</head>', PINCH_ZOOM_BLOCKER + '</head>', 1)
        changed = True

    # 3. Cache-bust JS entry bundles
    timestamp = int(time.time())
    if '_expo/static/js/web' in content:
        new_content = re.sub(r'(_expo/static/js/web/[^"]+\.js)(?:\?v=\d+)?', r'\1?v=' + str(timestamp), content)
        if new_content != content:
            content = new_content
            changed = True

    if changed:
        with open(path, 'w', encoding='utf-8') as f:
            f.write(content)
        print(f'[OK] Patched: {os.path.basename(path)}')
        patched += 1
    else:
        print(f'- Skipped (already OK): {os.path.basename(path)}')

print(f'\nDone. Patched {patched}/{len(html_files)} files.')
