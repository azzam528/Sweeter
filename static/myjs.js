// ==========================================
// SWEETER — CLIENT-SIDE JAVASCRIPT
// Features: Post, Reactions, Comment & Reply System
// ==========================================

// --- Helper Keamanan XSS & Sanitasi URL ---

function escapeHtml(str) {
  if (str === null || str === undefined) {
    return '';
  }
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function sanitizeAvatarUrl(url) {
  if (!url || typeof url !== 'string') {
    return '/static/profile_pics/profile_placeholder.png';
  }
  url = url.trim();
  // Cegah protokol berbahaya seperti javascript:, data:, vbscript:
  if (/^(javascript|data|vbscript):/i.test(url)) {
    return '/static/profile_pics/profile_placeholder.png';
  }
  if (url.startsWith('/static/')) {
    return encodeURI(url);
  }
  if (url.startsWith('/')) {
    return encodeURI('/static' + url);
  }
  return encodeURI('/static/' + url);
}

function sanitizePostImageUrl(url) {
  if (!url || typeof url !== 'string') {
    return '';
  }
  url = url.trim();
  if (/^(javascript|data|vbscript):/i.test(url)) {
    return '';
  }
  if (url.startsWith('/uploads/posts/') || url.startsWith('/uploads/communities/') || url.startsWith('/static/')) {
    return encodeURI(url);
  }
  return '';
}

function sanitizeCommunityImageUrl(url) {
  return sanitizePostImageUrl(url);
}

window.postImagesRegistry = window.postImagesRegistry || {};

function handle_post_image_error(imgEl) {
  if (!imgEl || imgEl.dataset.fallbackApplied) return;
  imgEl.dataset.fallbackApplied = '1';
  const parent = imgEl.parentElement;
  if (!parent) return;
  imgEl.style.display = 'none';
  const fallback = document.createElement('div');
  fallback.className = 'post-image-fallback';
  fallback.innerHTML = '<span class="material-symbols-outlined text-[24px]">broken_image</span><span>Gambar tidak tersedia</span>';
  parent.appendChild(fallback);
}

function render_post_images_html(images, galleryKey, isCompact = false) {
  if (!Array.isArray(images) || images.length === 0) {
    return '';
  }
  const validImages = images
    .map(img => ({
      url: sanitizePostImageUrl(img && img.url ? img.url : ''),
      filename: img && img.filename ? String(img.filename) : '',
      mime_type: img && img.mime_type ? String(img.mime_type) : ''
    }))
    .filter(img => img.url !== '');

  if (validImages.length === 0) {
    return '';
  }

  const limited = validImages.slice(0, 4);
  window.postImagesRegistry[galleryKey] = limited;

  const count = limited.length;
  const compactClass = isCompact ? ' post-media-grid-compact' : '';
  let itemsHtml = '';
  for (let i = 0; i < count; i++) {
    const imgUrl = escapeHtml(limited[i].url);
    const safeKey = escapeHtml(galleryKey);
    itemsHtml += `
      <div class="post-media-item" onclick="open_image_lightbox('${safeKey}', ${i}, event)">
        <img src="${imgUrl}" alt="Lampiran gambar ${i + 1}" loading="lazy" onerror="handle_post_image_error(this)"/>
      </div>
    `;
  }

  return `<div class="post-media-grid post-media-grid-${count}${compactClass}">${itemsHtml}</div>`;
}

function format_edited_timestamp(isoStr) {
  if (!isoStr) return '';
  const dt = new Date(isoStr);
  if (Number.isNaN(dt.getTime())) return '';
  try {
    return dt.toLocaleString('id-ID', {
      day: '2-digit',
      month: 'short',
      year: 'numeric',
      hour: '2-digit',
      minute: '2-digit'
    });
  } catch (e) {
    return dt.toISOString().slice(0, 16).replace('T', ' ');
  }
}

function build_edited_badge_html(postId, isEdited, editedAt, isStitch, canOpenHistory) {
  const formattedTs = editedAt ? format_edited_timestamp(editedAt) : '';
  const titleAttr = formattedTs ? `Diedit pada ${escapeHtml(formattedTs)}` : 'Postingan telah diedit';
  const labelText = formattedTs ? `· Edited (${escapeHtml(formattedTs)})` : '· Edited';
  const cursorAttr = canOpenHistory
    ? `onclick="open_edit_history('${escapeHtml(postId)}')" role="button" tabindex="0"`
    : '';

  if (isStitch) {
    const cls = `text-on-surface-variant font-caption text-caption italic ml-1 post-edited-indicator${canOpenHistory ? ' cursor-pointer hover:text-primary hover:underline' : ''}${isEdited ? '' : ' hidden'}`;
    return `<span class="${cls}" id="edited-badge-${postId}" title="${titleAttr}" ${cursorAttr}>${labelText}</span>`;
  }
  const clsBulma = `has-text-grey-light is-italic ml-1 post-edited-indicator${canOpenHistory ? ' is-clickable' : ''}${isEdited ? '' : ' is-hidden'}`;
  const styleBulma = canOpenHistory ? 'style="cursor:pointer;"' : '';
  return `<small class="${clsBulma}" id="edited-badge-${postId}" title="${titleAttr}" ${styleBulma} ${cursorAttr}>${labelText}</small>`;
}

function show_post_toast(msg, isError) {
  let $toast = $('#sweeter-post-toast');
  if (!$toast.length) {
    $toast = $(`
      <div id="sweeter-post-toast"
           class="fixed bottom-5 right-5 z-[60] hidden max-w-sm rounded-xl px-4 py-2.5 text-sm font-medium shadow-lg transition-all"
           role="status" aria-live="polite"></div>
    `);
    $(document.body).append($toast);
  }
  $toast
    .stop(true, true)
    .text(msg || '')
    .removeClass('bg-primary-container text-on-primary bg-error text-white')
    .addClass(isError ? 'bg-error text-white' : 'bg-primary-container text-on-primary')
    .css({
      backgroundColor: isError ? '#ba1a1a' : '#3e1b1b',
      color: '#ffffff'
    })
    .fadeIn(150);
  clearTimeout(window._sweeterPostToastTimer);
  window._sweeterPostToastTimer = setTimeout(() => {
    $toast.fadeOut(250);
  }, 2800);
}

// --- Helper Formatting Waktu & Angka ---

function time2str(date) {
  let today = new Date();
  let time = (today - date) / 1000 / 60;
  if (time < 60) {
    return parseInt(time) + ' minutes ago';
  }
  time = time / 60;
  if (time < 24) {
    return parseInt(time) + ' hours ago';
  }
  time = time / 24;
  if (time < 7) {
    return parseInt(time) + ' days ago';
  }
  let year = date.getFullYear();
  let month = date.getMonth() + 1;
  let day = date.getDate();

  return `${year}.${month}.${day}`;
}

function num2str(count) {
  if (count > 10000) {
    return parseInt(count / 1000) + 'k';
  }
  if (count > 500) {
    return parseInt(count / 100) / 10 + 'k';
  }
  if (count == 0) {
    return '';
  }
  return count;
}

// --- Handler Error AJAX Terpusat ---

function handle_ajax_error(xhr, defaultMsg) {
  if (xhr.status === 401) {
    alert('Sesi Anda telah berakhir atau belum login. Silakan login kembali.');
    window.location.href = '/login';
    return;
  }
  let errorMsg = defaultMsg;
  if (xhr.responseJSON && xhr.responseJSON.msg) {
    errorMsg = xhr.responseJSON.msg;
  } else if (xhr.responseText) {
    try {
      let res = JSON.parse(xhr.responseText);
      if (res.msg) errorMsg = res.msg;
    } catch (e) { }
  }
  alert(errorMsg);
}

// --- Posting Baru ---

function post() {
  let comment = $('#textarea-post').val();
  let today = new Date().toISOString();
  $.ajax({
    type: 'POST',
    url: '/posting',
    data: {
      comment_give: comment,
      date_give: today,
    },
    success: function (response) {
      $('#modal-post').removeClass('is-active');
      window.location.reload();
    },
    error: function (xhr) {
      handle_ajax_error(xhr, 'Gagal membuat postingan.');
    }
  });
}

// ==========================================
// FEED & TIMELINE CONTROLLERS (SWEETER V2)
// ==========================================

window.currentFeedTab = 'following';
window.feedNextCursor = null;
window.feedHasMore = false;
window.feedLoading = false;
window.currentProfileUsername = '';

function switch_feed_tab(targetTab) {
  if (targetTab === 'explore') {
    targetTab = 'latest';
  }
  if (targetTab !== 'following' && targetTab !== 'recommended' && targetTab !== 'latest') {
    targetTab = 'following';
  }
  window.currentFeedTab = targetTab;
  window.feedNextCursor = null;
  window.feedHasMore = false;

  $('.feed-tab').removeClass('text-primary font-bold').addClass('text-on-surface-variant font-medium');
  $('.feed-tab .tab-indicator').addClass('hidden');

  let $activeBtn = $(`#tab-${targetTab}`);
  if (!$activeBtn.length && targetTab === 'latest') {
    $activeBtn = $('#tab-explore');
  }
  $activeBtn.removeClass('text-on-surface-variant font-medium').addClass('text-primary font-bold');
  $activeBtn.find('.tab-indicator').removeClass('hidden');

  // Persist user's selected feed mode quietly on the server
  $.ajax({
    type: 'PUT',
    url: '/api/feed/preferences',
    contentType: 'application/json',
    data: JSON.stringify({ feed_mode: targetTab }),
  });

  get_posts('', targetTab, '', false);
}

function load_more_posts() {
  if (window.isNotificationsPage) {
    if (window.notifsLoading || !window.notifsHasMore || !window.notifsNextCursor) return;
    load_notifications(window.notifsNextCursor, true);
    return;
  }
  if (window.isBookmarksPage) {
    if (window.bookmarksLoading || !window.bookmarksHasMore || !window.bookmarksNextCursor) return;
    load_bookmarks(window.bookmarksNextCursor, true);
    return;
  }
  if (window.feedLoading || !window.feedHasMore || !window.feedNextCursor) return;
  get_posts(window.currentProfileUsername || '', window.currentFeedTab || 'following', window.feedNextCursor, true);
}

// --- Hashtag Linkifier Helper ---

function linkify_hashtags(escapedText) {
  if (!escapedText) return '';
  return escapedText.replace(/(^|[^\w/])#([a-zA-Z0-9_]{1,50})\b/g, function (match, prefix, tag) {
    return `${prefix}<a href="/explore/tags/${encodeURIComponent(tag.toLowerCase())}" class="text-primary hover:underline font-semibold no-underline" onclick="event.stopPropagation()">#${tag}</a>`;
  });
}

// --- Post Card Renderer (Stitch & Bulma) ---

function render_post_card(post, isStitch) {
  window.postsCache = window.postsCache || {};
  window.postsCache[post['_id']] = post;
  if (post['original_post'] && post['original_post']['_id']) {
    window.postsCache[post['original_post']['_id']] = post['original_post'];
  }

  let post_type = post['post_type'] || 'original';
  let orig = post['original_post'];

  let time_post = new Date(post['date']);
  let time_before = time2str(time_post);

  let avatar_url = sanitizeAvatarUrl(post['profile_pic_real']);
  let profile_name_escaped = escapeHtml(post['profile_name']);
  let username_escaped = escapeHtml(post['username']);
  let comment_raw_escaped = escapeHtml(post['comment']);
  let comment_escaped = linkify_hashtags(comment_raw_escaped);

  let is_edited = Boolean(post['is_edited']);
  let edited_at = post['edited_at'] || null;
  let is_mine = Boolean(post['is_mine']);
  let is_bookmarked = Boolean(post['is_bookmarked']);

  let class_heart = post['heart_by_me'] ? 'fa-heart' : 'fa-heart-o';
  let class_stars = post['stars_by_me'] ? 'fa-star' : 'fa-star-o';
  let class_thumbs = post['thumbs_by_me'] ? 'fa-thumbs-up' : 'fa-thumbs-o-up';

  let count_heart = post['count_heart'] || 0;
  let count_stars = post['count_stars'] || 0;
  let count_thumbs = post['count_thumbs'] || 0;
  let count_repost = post['count_repost'] || 0;
  let repost_by_me = Boolean(post['repost_by_me']);

  let count_comments = (post['count_comments'] !== undefined && post['count_comments'] !== null)
    ? post['count_comments']
    : 0;
  let display_comment_num = count_comments > 0 ? num2str(count_comments) : '0';

  let target_post_id = post['_id'];
  let display_images = Array.isArray(post['images']) ? post['images'] : [];
  let image_gallery_key = post['_id'];
  let repost_banner_stitch = '';
  let repost_banner_bulma = '';
  let quote_embed_stitch = '';
  let quote_embed_bulma = '';

  if (post_type === 'repost') {
    repost_banner_stitch = `
      <div class="flex items-center gap-1.5 text-on-surface-variant font-label-sm text-label-sm mb-2 pb-1 border-b border-surface-container-high/40">
        <i class="fa fa-retweet text-primary text-[14px]"></i>
        <a href="/user/${encodeURIComponent(post['username'])}" class="font-semibold text-on-surface hover:underline no-underline text-inherit">${profile_name_escaped}</a>
        <span>merepost</span>
      </div>
    `;
    repost_banner_bulma = `
      <div class="is-flex is-align-items-center mb-2 pb-1" style="border-bottom: 1px solid #f0f0f0; color: #7a7a7a; font-size: 0.8rem;">
        <span class="icon is-small mr-1"><i class="fa fa-retweet has-text-primary"></i></span>
        <a href="/user/${encodeURIComponent(post['username'])}" class="has-text-weight-semibold mr-1">${profile_name_escaped}</a>
        <span>merepost</span>
      </div>
    `;

    if (orig && !orig.is_deleted) {
      target_post_id = orig['_id'];
      avatar_url = sanitizeAvatarUrl(orig['profile_pic_real']);
      profile_name_escaped = escapeHtml(orig['profile_name']);
      username_escaped = escapeHtml(orig['username']);
      comment_raw_escaped = escapeHtml(orig['comment']);
      comment_escaped = linkify_hashtags(comment_raw_escaped);
      time_before = time2str(new Date(orig['date']));
      is_edited = Boolean(orig['is_edited']);
      edited_at = orig['edited_at'] || null;
      display_images = Array.isArray(orig['images']) ? orig['images'] : [];
      image_gallery_key = orig['_id'];

      class_heart = orig['heart_by_me'] ? 'fa-heart' : 'fa-heart-o';
      count_heart = orig['count_heart'] || 0;
      class_stars = orig['stars_by_me'] ? 'fa-star' : 'fa-star-o';
      count_stars = orig['count_stars'] || 0;
      class_thumbs = orig['thumbs_by_me'] ? 'fa-thumbs-up' : 'fa-thumbs-o-up';
      count_thumbs = orig['count_thumbs'] || 0;
      count_comments = (orig['count_comments'] !== undefined && orig['count_comments'] !== null) ? orig['count_comments'] : 0;
      display_comment_num = count_comments > 0 ? num2str(count_comments) : '0';
      count_repost = orig['count_repost'] || 0;
      repost_by_me = Boolean(orig['repost_by_me']);
      is_bookmarked = Boolean(orig['is_bookmarked']);
    } else {
      display_images = [];
      comment_escaped = '<span class="italic text-on-surface-variant font-body-sm">Postingan asli telah dihapus atau tidak tersedia.</span>';
    }
  } else if (post_type === 'quote') {
    target_post_id = post['_id'];
    if (!orig || orig.is_deleted) {
      quote_embed_stitch = `
        <div class="mt-2 mb-space-md p-3.5 rounded-xl border border-outline-variant/50 bg-surface-container-low text-on-surface-variant font-body-sm italic flex items-center gap-2">
          <span class="material-symbols-outlined text-[18px] text-outline">info</span>
          <span>Postingan asli telah dihapus atau tidak tersedia.</span>
        </div>
      `;
      quote_embed_bulma = `
        <div class="notification is-light p-3 mt-2 mb-3" style="border: 1px solid #dbdbdb; border-radius: 8px;">
          <span class="icon is-small mr-1"><i class="fa fa-info-circle"></i></span>
          <span class="is-italic is-size-7">Postingan asli telah dihapus atau tidak tersedia.</span>
        </div>
      `;
    } else {
      let orig_quote_comment = linkify_hashtags(escapeHtml(orig['comment']));
      let orig_quote_images_html = render_post_images_html(orig['images'] || [], `quote-orig-${post['_id']}`, true);
      quote_embed_stitch = `
        <div class="mt-2 mb-space-md p-3.5 rounded-xl border border-outline-variant/60 bg-surface-container-low/60 hover:bg-surface-container-low transition-colors cursor-pointer" onclick="window.location.href='/post/${encodeURIComponent(orig._id)}'">
          <div class="flex items-center gap-2 mb-1.5">
            <img src="${sanitizeAvatarUrl(orig.profile_pic_real)}" alt="${escapeHtml(orig.profile_name)}" class="w-5 h-5 rounded-full object-cover shrink-0" onerror="this.src='/static/profile_pics/profile_placeholder.png'"/>
            <span class="font-label-sm font-semibold text-on-surface">${escapeHtml(orig.profile_name)}</span>
            <span class="font-caption text-on-surface-variant">@${escapeHtml(orig.username)}</span>
            <span class="font-caption text-on-surface-variant">·</span>
            <span class="font-caption text-on-surface-variant">${time2str(new Date(orig.date))}</span>
          </div>
          ${orig_quote_comment ? `<p class="font-body-sm text-on-surface whitespace-pre-wrap leading-relaxed m-0 line-clamp-4">${orig_quote_comment}</p>` : ''}
          ${orig_quote_images_html}
        </div>
      `;
      quote_embed_bulma = `
        <div class="box is-light p-3 mt-2 mb-3" style="border: 1px solid #dbdbdb; border-radius: 8px; cursor: pointer;" onclick="window.location.href='/post/${encodeURIComponent(orig._id)}'">
          <div class="is-flex is-align-items-center mb-1">
            <figure class="image is-20x20 mr-2">
              <img class="is-rounded" src="${sanitizeAvatarUrl(orig.profile_pic_real)}" onerror="this.src='/static/profile_pics/profile_placeholder.png'">
            </figure>
            <strong class="is-size-7">${escapeHtml(orig.profile_name)}</strong>
            <small class="has-text-grey ml-1 is-size-7">@${escapeHtml(orig.username)} · ${time2str(new Date(orig.date))}</small>
          </div>
          ${orig_quote_comment ? `<p class="is-size-7">${orig_quote_comment}</p>` : ''}
          ${orig_quote_images_html}
        </div>
      `;
    }
  }

  let post_images_html = render_post_images_html(display_images, image_gallery_key, false);

  const poll_source_post = (post_type === 'repost' && orig && !orig.is_deleted) ? orig : post;
  let post_poll_html = '';
  if (poll_source_post && poll_source_post.post_type === 'poll' && poll_source_post.poll) {
    post_poll_html = render_poll_card_html(poll_source_post, target_post_id, isStitch);
  }

  if (post_type === 'quote' && orig && !orig.is_deleted && orig.post_type === 'poll' && orig.poll) {
    const qPoll = orig.poll;
    const qPollBadge = `<div class="mt-2 pt-2 border-t border-outline-variant/40 flex items-center justify-between text-[11px] text-on-surface-variant"><span><i class="fa fa-bar-chart mr-1"></i>Polling · ${Number(qPoll.total_votes || 0)} suara</span><span>${qPoll.is_closed ? 'Ditutup' : 'Aktif'}</span></div>`;
    quote_embed_stitch = quote_embed_stitch.replace('</div>\n      `;', '');
    if (quote_embed_stitch.lastIndexOf('</div>') !== -1) {
      const idx = quote_embed_stitch.lastIndexOf('</div>');
      quote_embed_stitch = quote_embed_stitch.slice(0, idx) + qPollBadge + quote_embed_stitch.slice(idx);
    }
  }

  const displayCommSlug = (post_type === 'repost' && orig) ? orig.community_slug : post.community_slug;
  const displayCommName = (post_type === 'repost' && orig) ? orig.community_name : post.community_name;
  let community_pill_html = '';
  if (displayCommSlug) {
    const safeCommSlug = escapeHtml(displayCommSlug);
    const safeCommLabel = escapeHtml(displayCommName || displayCommSlug);
    community_pill_html = `<a href="/communities/${encodeURIComponent(displayCommSlug)}" class="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-secondary-container/80 text-on-secondary-container text-[11px] font-semibold hover:bg-secondary-container no-underline" title="Komunitas ${safeCommLabel}"><span class="material-symbols-outlined text-[12px]">groups</span><span>c/${safeCommSlug}</span></a>`;
  }

  if (isStitch) {
    const can_open_history = Boolean(is_mine && post_type !== 'repost');
    let edited_badge = build_edited_badge_html(post['_id'], is_edited, edited_at, true, can_open_history);

    let mod_post_actions = '';
    if (post['can_moderate_community'] && post['community_id']) {
      const safeCommId = escapeHtml(post['community_id']);
      const isPinned = Boolean(post['is_pinned']);
      mod_post_actions = `
        <button type="button" onclick="toggle_community_pin_post('${safeCommId}', '${post['_id']}', ${isPinned})" class="p-1 rounded-full hover:bg-surface-container-high transition-colors border-0 bg-transparent cursor-pointer ${isPinned ? 'text-primary font-bold' : 'text-on-surface-variant hover:text-primary'}" title="${isPinned ? 'Lepas Pin Post' : 'Sematkan Post'}">
          <span class="material-symbols-outlined text-[18px]">push_pin</span>
        </button>
        ${!is_mine ? `
        <button type="button" onclick="confirm_mod_delete_post('${safeCommId}', '${post['_id']}')" class="p-1 rounded-full hover:bg-error-container hover:text-error transition-colors text-on-surface-variant border-0 bg-transparent cursor-pointer" title="Hapus Post (Moderator)">
          <span class="material-symbols-outlined text-[18px]">shield_lock</span>
        </button>` : ''}
      `;
    }

    let owner_actions = '';
    if (post_type === 'repost') {
      if (is_mine || mod_post_actions) {
        owner_actions = `
        <div class="flex items-center gap-space-xs text-on-surface-variant">
          ${mod_post_actions}
          ${is_mine ? `<button type="button" onclick="delete_post('${post['_id']}')" class="p-1 rounded-full hover:bg-error-container hover:text-error transition-colors text-on-surface-variant border-0 bg-transparent cursor-pointer" title="Hapus Repost">
            <span class="material-symbols-outlined text-[18px]">delete</span>
          </button>` : ''}
        </div>`;
      }
    } else {
      if (is_mine) {
        owner_actions = `
        <div class="flex items-center gap-space-xs text-on-surface-variant">
          ${mod_post_actions}
          <a href="/analytics/posts/${encodeURIComponent(post['_id'])}" class="p-1 rounded-full hover:bg-surface-container-high transition-colors text-on-surface-variant hover:text-primary no-underline flex items-center" title="Post Analytics">
            <span class="material-symbols-outlined text-[18px]">bar_chart</span>
          </a>
          <button type="button" id="history-btn-${post['_id']}" onclick="open_edit_history('${post['_id']}')" class="p-1 rounded-full hover:bg-surface-container-high transition-colors text-on-surface-variant hover:text-primary border-0 bg-transparent cursor-pointer ${is_edited ? '' : 'hidden'}" title="Riwayat Edit">
            <span class="material-symbols-outlined text-[18px]">history</span>
          </button>
          <button type="button" onclick="open_edit_post('${post['_id']}')" class="p-1 rounded-full hover:bg-surface-container-high transition-colors text-on-surface-variant hover:text-on-surface border-0 bg-transparent cursor-pointer" title="Edit Post">
            <span class="material-symbols-outlined text-[18px]">edit</span>
          </button>
          <button type="button" onclick="delete_post('${post['_id']}')" class="p-1 rounded-full hover:bg-error-container hover:text-error transition-colors text-on-surface-variant border-0 bg-transparent cursor-pointer" title="Hapus Post">
            <span class="material-symbols-outlined text-[18px]">delete</span>
          </button>
        </div>`;
      } else {
        const curFb = post['feed_feedback'] || '';
        owner_actions = `
        <div class="flex items-center gap-0.5 text-on-surface-variant">
          ${mod_post_actions}
          <button type="button" onclick="toggle_feed_feedback('${target_post_id}', 'more_like_this')" id="fb-more-${target_post_id}"
                  class="p-1 rounded-full hover:bg-surface-container-high transition-colors border-0 bg-transparent cursor-pointer ${curFb === 'more_like_this' ? 'text-primary font-bold' : 'text-on-surface-variant hover:text-primary'}" title="Lihat lebih banyak seperti ini" aria-label="more like this">
            <span class="material-symbols-outlined text-[17px]">thumb_up</span>
          </button>
          <button type="button" onclick="toggle_feed_feedback('${target_post_id}', 'not_interested')" id="fb-less-${target_post_id}"
                  class="p-1 rounded-full hover:bg-surface-container-high transition-colors border-0 bg-transparent cursor-pointer ${curFb === 'not_interested' ? 'text-error font-bold' : 'text-on-surface-variant hover:text-error'}" title="Tidak tertarik" aria-label="not interested">
            <span class="material-symbols-outlined text-[17px]">thumb_down</span>
          </button>
          <button type="button" onclick="submit_feed_feedback('${target_post_id}', 'hide')" id="fb-hide-${target_post_id}"
                  class="p-1 rounded-full hover:bg-surface-container-high transition-colors text-on-surface-variant hover:text-error border-0 bg-transparent cursor-pointer" title="Sembunyikan postingan ini" aria-label="hide post">
            <span class="material-symbols-outlined text-[17px]">visibility_off</span>
          </button>
          <button type="button" onclick="open_report_modal('post', '${target_post_id}', '${username_escaped}')" class="p-1 rounded-full hover:bg-surface-container-high transition-colors text-on-surface-variant hover:text-primary border-0 bg-transparent cursor-pointer" title="Laporkan Postingan">
            <span class="material-symbols-outlined text-[18px]">flag</span>
          </button>
        </div>`;
      }
    }

    const pinned_banner_stitch = post['is_pinned']
      ? `<div class="flex items-center gap-1.5 text-primary font-label-sm text-label-sm mb-2 pb-1 border-b border-surface-container-high/40"><span class="material-symbols-outlined text-[15px]">push_pin</span><span>Disematkan oleh Moderator</span></div>`
      : '';

    const rec_banner_stitch = post['recommendation_reason']
      ? `<div class="flex items-center gap-1.5 text-primary/90 font-caption text-caption mb-2 pb-1 border-b border-surface-container-high/40"><span class="material-symbols-outlined text-[14px]">auto_awesome</span><span>${escapeHtml(post['recommendation_reason'])}</span></div>`
      : '';

    return `
    <article class="bg-surface-container-lowest rounded-xl p-space-md shadow-sm transition-all hover:shadow-md mb-space-md" id="${post['_id']}" data-post-analytics-id="${escapeHtml(target_post_id)}" data-community-id="${escapeHtml(post['community_id'] || '')}">
      ${pinned_banner_stitch}
      ${rec_banner_stitch}
      ${repost_banner_stitch}
      <!-- Post Header -->
      <div class="flex items-center justify-between mb-space-sm">
        <div class="flex items-center gap-space-sm min-w-0">
          <a href="/user/${encodeURIComponent(post_type === 'repost' && orig ? orig.username : post['username'])}" class="shrink-0">
            <img class="w-10 h-10 rounded-full object-cover shrink-0" src="${avatar_url}" alt="${profile_name_escaped}" onerror="this.src='/static/profile_pics/profile_placeholder.png'"/>
          </a>
          <div class="flex flex-col min-w-0">
            <div class="flex items-center gap-space-xs flex-wrap">
              <a href="/user/${encodeURIComponent(post_type === 'repost' && orig ? orig.username : post['username'])}" class="font-label-md text-label-md text-on-surface font-semibold truncate hover:underline no-underline text-inherit">${profile_name_escaped}</a>
              ${community_pill_html}
            </div>
            <div class="flex items-center gap-space-xs text-on-surface-variant font-caption text-caption">
              <span>@${username_escaped}</span>
              <span>·</span>
              <a href="/post/${encodeURIComponent(target_post_id)}" class="text-inherit hover:underline no-underline">${time_before}</a>
              ${edited_badge}
            </div>
          </div>
        </div>
        ${owner_actions}
      </div>

      <!-- Post Body -->
      <p class="font-body-md text-body-md text-on-surface ${comment_escaped ? 'mb-space-sm' : 'hidden'} leading-relaxed whitespace-pre-wrap" id="post-text-${post['_id']}">${comment_escaped}</p>

      <!-- Post Media -->
      <div id="post-media-${post['_id']}">${post_images_html}</div>

      <!-- Post Poll -->
      <div id="post-poll-container-${target_post_id}" data-poll-post-id="${escapeHtml(target_post_id)}">${post_poll_html}</div>

      ${quote_embed_stitch}

      <!-- Inline Edit Box -->
      ${post_type !== 'repost' ? `
      <div id="edit-box-${post['_id']}" class="hidden mb-space-md bg-surface-container-low p-space-sm rounded-lg">
        <textarea id="edit-textarea-${post['_id']}" class="w-full bg-surface-container-lowest rounded-lg p-space-sm font-body-md text-body-md text-on-surface placeholder:text-on-surface-variant focus:outline-none focus:ring-1 focus:ring-primary-container resize-none transition-all" rows="3" maxlength="5000">${comment_raw_escaped}</textarea>
        <div id="edit-images-section-${post['_id']}" class="mt-space-xs"></div>
        <div id="edit-feedback-${post['_id']}" class="hidden mt-1.5 text-xs font-medium text-error"></div>
        <div class="flex items-center justify-between gap-space-xs mt-space-xs">
          <div class="flex items-center gap-2">
            <input type="file" id="edit-image-input-${post['_id']}" accept="image/jpeg,image/png,image/webp,.jpg,.jpeg,.png,.webp" multiple class="hidden" onchange="handle_edit_image_select('${post['_id']}', this)"/>
            <button type="button" onclick="$('#edit-image-input-${post['_id']}').click()" class="px-space-sm py-1 font-label-sm text-label-sm text-on-surface-variant hover:bg-surface-container-high hover:text-primary rounded-full border-0 bg-transparent cursor-pointer flex items-center gap-1" title="Tambah / Ubah Gambar">
              <span class="material-symbols-outlined text-[16px]">image</span>
              <span>Gambar</span>
            </button>
          </div>
          <div class="flex items-center gap-space-xs">
            <button type="button" onclick="cancel_edit_post('${post['_id']}')" class="px-space-sm py-1 font-label-sm text-label-sm text-on-surface-variant hover:bg-surface-container-high rounded-full border-0 bg-transparent cursor-pointer">Batal</button>
            <button type="button" onclick="submit_edit_post('${post['_id']}')" class="px-space-md py-1 bg-primary-container text-on-primary font-label-sm text-label-sm rounded-full hover:bg-primary transition-colors border-0 cursor-pointer btn-save-edit">Simpan</button>
          </div>
        </div>
      </div>` : ''}

      <!-- Action Counter Toolbar -->
      <div class="flex items-center justify-between text-on-surface-variant font-label-sm text-label-sm mb-space-md pt-space-xs">
        <div class="flex items-center gap-space-md">
          <a class="flex items-center gap-1 group hover:text-primary transition-colors cursor-pointer text-inherit no-underline ${class_heart === 'fa-heart' ? 'text-primary font-bold' : ''}" aria-label="heart" onclick="toggle_like('${target_post_id}', 'heart')">
            <span class="icon is-small">
              <i class="fa ${class_heart}" aria-hidden="true"></i>
            </span>&nbsp;<span class="like-num">${count_heart}</span>
          </a>
          <a class="flex items-center gap-1 group hover:text-primary transition-colors cursor-pointer text-inherit no-underline ${class_stars === 'fa-star' ? 'text-primary font-bold' : ''}" aria-label="stars" onclick="toggle_stars('${target_post_id}', 'stars')">
            <span class="icon is-small">
              <i class="fa ${class_stars}" aria-hidden="true"></i>
            </span>&nbsp;<span class="star-num">${num2str(count_stars)}</span>
          </a>
          <a class="flex items-center gap-1 group hover:text-primary transition-colors cursor-pointer text-inherit no-underline ${class_thumbs === 'fa-thumbs-up' ? 'text-primary font-bold' : ''}" aria-label="thumbs" onclick="toggle_thumbs('${target_post_id}', 'thumbs')">
            <span class="icon is-small">
              <i class="fa ${class_thumbs}" aria-hidden="true"></i>
            </span>&nbsp;<span class="thumbs-num">${num2str(count_thumbs)}</span>
          </a>

          <!-- Repost Menu Dropdown Button -->
          <div class="relative inline-block repost-menu-container">
            <button type="button" class="flex items-center gap-1 group hover:text-primary transition-colors cursor-pointer text-inherit no-underline btn-repost border-0 bg-transparent p-0 ${repost_by_me ? 'text-primary font-bold' : ''}" aria-label="repost" onclick="toggle_repost_dropdown('${target_post_id}', event)" title="Repost / Kutip">
              <span class="icon is-small">
                <i class="fa fa-retweet ${repost_by_me ? 'text-primary' : ''}" id="repost-icon-${target_post_id}" aria-hidden="true"></i>
              </span>&nbsp;<span class="repost-num" id="repost-num-${target_post_id}">${num2str(count_repost)}</span>
            </button>
            <div id="repost-dropdown-${target_post_id}" class="hidden absolute left-0 bottom-full mb-1 z-30 bg-surface-container-lowest border border-outline-variant/30 rounded-xl shadow-lg py-1.5 w-44 text-left font-label-md text-label-md">
              <button type="button" class="w-full text-left px-3.5 py-2 hover:bg-surface-container-high transition-colors flex items-center gap-2 border-0 bg-transparent cursor-pointer text-on-surface" onclick="toggle_repost('${target_post_id}'); hide_all_repost_dropdowns();">
                <i class="fa fa-retweet ${repost_by_me ? 'text-primary' : ''}"></i>
                <span>${repost_by_me ? 'Batalkan Repost' : 'Repost'}</span>
              </button>
              <button type="button" class="w-full text-left px-3.5 py-2 hover:bg-surface-container-high transition-colors flex items-center gap-2 border-0 bg-transparent cursor-pointer text-on-surface" onclick="open_quote_modal('${target_post_id}'); hide_all_repost_dropdowns();">
                <i class="fa fa-quote-left"></i>
                <span>Kutip Postingan</span>
              </button>
            </div>
          </div>

          <!-- Comments Button -->
          <a class="flex items-center gap-1 text-primary-container font-semibold btn-toggle-comment cursor-pointer text-inherit no-underline" aria-label="comment" onclick="toggle_comments('${target_post_id}')" title="Komentar">
            <span class="icon is-small">
              <i class="fa fa-comment-o" aria-hidden="true"></i>
            </span>&nbsp;<span class="comment-num" data-count="${count_comments}">${display_comment_num}</span>
          </a>
        </div>

        <!-- Bookmark & Collections Picker Buttons -->
        <div class="flex items-center gap-2">
          <a class="flex items-center gap-1 group hover:text-primary transition-colors cursor-pointer text-inherit no-underline btn-bookmark ${is_bookmarked ? 'text-primary font-bold' : ''}" aria-label="bookmark" onclick="toggle_bookmark('${target_post_id}')" title="Bookmark">
            <span class="icon is-small">
              <i class="fa ${is_bookmarked ? 'fa-bookmark text-primary' : 'fa-bookmark-o'}" id="bookmark-icon-${target_post_id}" aria-hidden="true"></i>
            </span>
          </a>
          <button type="button" class="flex items-center gap-0.5 hover:text-primary transition-colors cursor-pointer border-0 bg-transparent p-0 text-inherit btn-bookmark-collections ${(Array.isArray(post['bookmark_collection_ids']) && post['bookmark_collection_ids'].length) ? 'text-primary font-bold' : ''}" aria-label="bookmark-collections" id="bookmark-col-btn-${target_post_id}" onclick="open_bookmark_collections_picker('${target_post_id}')" title="Simpan ke Koleksi">
            <span class="material-symbols-outlined text-[18px]">create_new_folder</span>
          </button>
        </div>
      </div>

      <!-- Container Komentar (Collapsible) -->
      <div class="comment-section is-hidden bg-surface-container-low rounded-lg p-space-md mt-space-sm" id="comments-section-${target_post_id}">
        <!-- Form Input Komentar Utama -->
        <div class="comment-form mb-3">
          <div class="flex items-center gap-space-sm">
            <div class="flex-1 relative flex items-center">
              <input class="w-full bg-surface-container-lowest rounded-full py-space-xs pl-space-md pr-20 font-body-sm text-body-sm text-on-surface placeholder:text-on-surface-variant focus:outline-none focus:ring-1 focus:ring-primary-container comment-input" id="input-comment-${target_post_id}" type="text" placeholder="Tulis komentar..." maxlength="2000" onkeydown="if(event.key==='Enter'){submit_comment('${target_post_id}');}" />
              <button class="absolute right-1 px-space-sm py-1 bg-primary-container text-on-primary font-label-sm text-label-sm rounded-full hover:bg-primary transition-colors btn-submit-comment border-0 cursor-pointer" onclick="submit_comment('${target_post_id}')">
                Reply
              </button>
            </div>
          </div>
          ${post['community_id'] ? `<div class="mt-1.5 flex items-center justify-between"><button type="button" onclick="toggle_comment_rules_helper('${escapeHtml(post['community_id'])}', '${target_post_id}')" class="text-[11px] font-semibold text-primary bg-transparent border-0 p-0 cursor-pointer hover:underline inline-flex items-center gap-1"><span class="material-symbols-outlined text-[13px]">policy</span><span>Lihat Aturan Komunitas</span></button></div><div id="comment-rules-preview-${target_post_id}" class="hidden mt-1.5 p-2.5 rounded-lg bg-surface-container-lowest border border-outline-variant/40 text-xs text-on-surface-variant"></div>` : ''}
        </div>

        <!-- Container List Komentar (Tree) -->
        <div class="comment-list" id="comments-list-${target_post_id}"></div>
      </div>
    </article>
    `;
  } else {
    const can_open_history_bulma = Boolean(is_mine && post_type !== 'repost');
    let edited_badge_bulma = build_edited_badge_html(post['_id'], is_edited, edited_at, false, can_open_history_bulma);

    let owner_actions_bulma = '';
    if (post_type === 'repost') {
      if (is_mine) {
        owner_actions_bulma = `
        <div class="media-right">
          <button type="button" class="button is-small is-white has-text-danger" onclick="delete_post('${post['_id']}')" title="Hapus Repost"><i class="fa fa-trash"></i></button>
        </div>`;
      }
    } else {
      if (is_mine) {
        owner_actions_bulma = `
        <div class="media-right">
          <a href="/analytics/posts/${encodeURIComponent(post['_id'])}" class="button is-small is-white" title="Post Analytics"><i class="fa fa-bar-chart"></i></a>
          <button type="button" id="history-btn-${post['_id']}" class="button is-small is-white ${is_edited ? '' : 'is-hidden'}" onclick="open_edit_history('${post['_id']}')" title="Riwayat Edit"><i class="fa fa-history"></i></button>
          <button type="button" class="button is-small is-white" onclick="open_edit_post('${post['_id']}')" title="Edit"><i class="fa fa-pencil"></i></button>
          <button type="button" class="button is-small is-white has-text-danger" onclick="delete_post('${post['_id']}')" title="Hapus"><i class="fa fa-trash"></i></button>
        </div>`;
      } else {
        owner_actions_bulma = `
        <div class="media-right">
          <button type="button" class="button is-small is-white has-text-grey" onclick="open_report_modal('post', '${target_post_id}', '${username_escaped}')" title="Laporkan Postingan"><i class="fa fa-flag"></i></button>
        </div>`;
      }
    }

    return `
    <div class="box" id="${post['_id']}" data-post-analytics-id="${escapeHtml(target_post_id)}">
      ${repost_banner_bulma}
      <article class="media">
        <div class="media-left">
          <a class="image is-64x64" href="/user/${encodeURIComponent(post_type === 'repost' && orig ? orig.username : post['username'])}">
            <img class="is-rounded" src="${avatar_url}" alt="${profile_name_escaped}"/>
          </a>
        </div>
        <div class="media-content">
          <div class="content">
            <p>
              <strong>${profile_name_escaped}</strong> <small>@${username_escaped}</small>
              <a href="/post/${encodeURIComponent(target_post_id)}" class="has-text-grey"><small>${time_before}</small></a>
              ${edited_badge_bulma}
              <br/>
              <span id="post-text-${post['_id']}">${comment_escaped}</span>
            </p>
            <div id="post-media-${post['_id']}">${post_images_html}</div>
            <div id="post-poll-container-${target_post_id}" data-poll-post-id="${escapeHtml(target_post_id)}">${post_poll_html}</div>
            ${quote_embed_bulma}
            ${post_type !== 'repost' ? `
            <div id="edit-box-${post['_id']}" class="is-hidden mb-3">
              <textarea id="edit-textarea-${post['_id']}" class="textarea is-small" rows="3" maxlength="5000">${comment_raw_escaped}</textarea>
              <div id="edit-images-section-${post['_id']}" class="mt-2"></div>
              <p id="edit-feedback-${post['_id']}" class="help is-danger is-hidden mt-1"></p>
              <div class="buttons is-right mt-1">
                <input type="file" id="edit-image-input-${post['_id']}" accept="image/jpeg,image/png,image/webp,.jpg,.jpeg,.png,.webp" multiple class="is-hidden" onchange="handle_edit_image_select('${post['_id']}', this)"/>
                <button type="button" class="button is-small is-light" onclick="$('#edit-image-input-${post['_id']}').click()">Gambar</button>
                <button type="button" class="button is-small is-light" onclick="cancel_edit_post('${post['_id']}')">Batal</button>
                <button type="button" class="button is-small is-sparta btn-save-edit" onclick="submit_edit_post('${post['_id']}')">Simpan</button>
              </div>
            </div>` : ''}
          </div>
          <nav class="level is-mobile mb-2">
            <div class="level-left"> 
              <a class="level-item is-sparta" aria-label="heart" onclick="toggle_like('${target_post_id}', 'heart')">
                <span class="icon is-small">
                  <i class="fa ${class_heart}" aria-hidden="true"></i>
                </span>&nbsp;<span class="like-num">${count_heart}</span>
              </a>
              <a class="level-item is-sparta" aria-label="stars" onclick="toggle_stars('${target_post_id}', 'stars')">
                <span class="icon is-small">
                  <i class="fa ${class_stars}" aria-hidden="true"></i>
                </span>&nbsp;<span class="star-num">${num2str(count_stars)}</span>
              </a>
              <a class="level-item is-sparta" aria-label="thumbs" onclick="toggle_thumbs('${target_post_id}', 'thumbs')">
                <span class="icon is-small">
                  <i class="fa ${class_thumbs}" aria-hidden="true"></i>
                </span>&nbsp;<span class="thumbs-num">${num2str(count_thumbs)}</span>
              </a>

              <!-- Bulma Repost Menu Dropdown Button -->
              <div class="level-item is-sparta repost-menu-container" style="position: relative;">
                <a class="is-sparta btn-repost ${repost_by_me ? 'has-text-primary has-text-weight-bold' : ''}" aria-label="repost" onclick="toggle_repost_dropdown('${target_post_id}', event)" title="Repost / Kutip">
                  <span class="icon is-small"><i class="fa fa-retweet ${repost_by_me ? 'has-text-primary' : ''}" id="repost-icon-bulma-${target_post_id}"></i></span>&nbsp;<span class="repost-num" id="repost-num-bulma-${target_post_id}">${num2str(count_repost)}</span>
                </a>
                <div id="repost-dropdown-${target_post_id}" class="is-hidden" style="position: absolute; bottom: 100%; left: 0; background: white; border: 1px solid #dbdbdb; border-radius: 6px; box-shadow: 0 4px 12px rgba(0,0,0,0.1); z-index: 30; min-width: 160px; padding: 4px 0;">
                  <a class="dropdown-item is-size-7" onclick="toggle_repost('${target_post_id}'); hide_all_repost_dropdowns();" style="display: flex; align-items: center; gap: 6px; padding: 6px 12px; color: #363636;">
                    <i class="fa fa-retweet ${repost_by_me ? 'has-text-primary' : ''}"></i>
                    <span>${repost_by_me ? 'Batalkan Repost' : 'Repost'}</span>
                  </a>
                  <a class="dropdown-item is-size-7" onclick="open_quote_modal('${target_post_id}'); hide_all_repost_dropdowns();" style="display: flex; align-items: center; gap: 6px; padding: 6px 12px; color: #363636;">
                    <i class="fa fa-quote-left"></i>
                    <span>Kutip Postingan</span>
                  </a>
                </div>
              </div>

              <!-- Comments Button -->
              <a class="level-item is-sparta btn-toggle-comment" aria-label="comment" onclick="toggle_comments('${target_post_id}')" title="Komentar">
                <span class="icon is-small">
                  <i class="fa fa-comment-o" aria-hidden="true"></i>
                </span>&nbsp;<span class="comment-num" data-count="${count_comments}">${display_comment_num}</span>
              </a>
            </div>
            <div class="level-right">
              <a class="level-item is-sparta btn-bookmark ${is_bookmarked ? 'has-text-primary' : ''}" aria-label="bookmark" onclick="toggle_bookmark('${target_post_id}')" title="Bookmark">
                <span class="icon is-small"><i class="fa ${is_bookmarked ? 'fa-bookmark' : 'fa-bookmark-o'}" id="bookmark-icon-${target_post_id}"></i></span>
              </a>
              <a class="level-item is-sparta btn-bookmark-collections ${(Array.isArray(post['bookmark_collection_ids']) && post['bookmark_collection_ids'].length) ? 'has-text-primary' : ''}" aria-label="bookmark-collections" id="bookmark-col-btn-${target_post_id}" onclick="open_bookmark_collections_picker('${target_post_id}')" title="Simpan ke Koleksi">
                <span class="icon is-small"><i class="fa fa-folder-o"></i></span>
              </a>
            </div>
          </nav>

          <!-- Container Komentar (Collapsible) -->
          <div class="comment-section is-hidden" id="comments-section-${target_post_id}">
            <hr class="comment-divider"/>
            
            <!-- Form Input Komentar Utama -->
            <div class="comment-form mb-3">
              <div class="field has-addons">
                <div class="control is-expanded">
                  <input class="input is-small is-rounded comment-input" id="input-comment-${target_post_id}" type="text" placeholder="Tulis komentar..." maxlength="2000" onkeydown="if(event.key==='Enter'){submit_comment('${target_post_id}');}" />
                </div>
                <div class="control">
                  <button class="button is-small is-sparta is-rounded btn-submit-comment" onclick="submit_comment('${target_post_id}')">
                    <span class="icon is-small"><i class="fa fa-paper-plane"></i></span>
                    <span>Kirim</span>
                  </button>
                </div>
              </div>
            </div>

            <!-- Container List Komentar (Tree) -->
            <div class="comment-list" id="comments-list-${target_post_id}"></div>
          </div>

        </div>
        ${owner_actions_bulma}
      </article>
    </div>
    `;
  }
}

// --- Pengambilan & Rendering Feed Postingan ---

function get_posts(username, tab, cursor, append = false) {
  if (username === undefined || username === null) {
    username = '';
  }
  if (!tab) {
    tab = window.currentFeedTab || 'following';
  }
  if (!cursor) {
    cursor = '';
  }

  window.currentProfileUsername = username;
  window.feedLoading = true;

  let isStitch = $('body').hasClass('bg-background');

  if (append) {
    $('#feed-loading').removeClass('hidden');
    $('#load-more-btn').prop('disabled', true).html('<i class="fa fa-spinner fa-spin mr-1"></i> Memuat...');
  } else {
    $('#load-more-container').addClass('hidden');
    if (isStitch) {
      $('#post-box').html(`
        <div class="text-center text-on-surface-variant py-8 font-body-sm">
          <i class="fa fa-spinner fa-spin text-xl text-primary mr-2"></i> Memuat postingan…
        </div>
      `);
    } else {
      $('#post-box').html(`
        <div class="has-text-centered py-6">
          <span class="icon"><i class="fa fa-spinner fa-spin"></i></span>
          <p class="has-text-grey is-size-7 mt-1">Memuat postingan...</p>
        </div>
      `);
    }
  }

  let requestUrl = `/get_posts?username_give=${encodeURIComponent(username)}&tab=${encodeURIComponent(tab)}&limit=10`;
  if (cursor) {
    requestUrl += `&cursor=${encodeURIComponent(cursor)}`;
  }

  $.ajax({
    type: 'GET',
    url: requestUrl,
    data: {},
    success: function (response) {
      if (response['result'] === 'success') {
        let posts = response['posts'] || [];

        window.feedNextCursor = response['next_cursor'];
        window.feedHasMore = Boolean(response['has_more']);

        if (!append) {
          $('#post-box').empty();
        }

        if (!posts || posts.length === 0) {
          if (!append) {
            if (isStitch) {
              if (username) {
                // Empty state profil
                $('#post-box').html(`
                  <div class="text-center text-on-surface-variant py-12 bg-surface-container-lowest rounded-xl p-6 shadow-sm">
                    <span class="material-symbols-outlined text-[36px] text-outline block mb-2 mx-auto">article</span>
                    <p class="font-body-md text-body-md text-on-surface font-semibold mb-1">Belum ada postingan</p>
                    <p class="font-caption text-caption text-on-surface-variant">Pengguna ini belum membagikan kiriman apapun.</p>
                  </div>
                `);
              } else if (tab === 'following') {
                // Empty state timeline personal
                $('#post-box').html(`
                  <div class="text-center py-12 px-6 bg-surface-container-lowest rounded-xl shadow-sm my-2">
                    <span class="material-symbols-outlined text-[44px] text-outline-variant mb-2 block mx-auto">group_add</span>
                    <h3 class="font-headline-sm text-[17px] font-bold text-on-surface mb-1">Timeline Anda masih sepi</h3>
                    <p class="font-body-sm text-secondary max-w-sm mx-auto mb-4 leading-relaxed">
                      Ikuti pengguna lain untuk melihat kiriman mereka di sini, atau beralih ke tab Jelajahi untuk melihat kiriman publik.
                    </p>
                    <button type="button" onclick="switch_feed_tab('explore')" class="px-5 py-2 rounded-full bg-primary-container text-on-primary font-label-md text-label-md hover:bg-primary transition-all border-0 cursor-pointer shadow-sm">
                      Jelajahi Postingan
                    </button>
                  </div>
                `);
              } else {
                // Empty state explore
                $('#post-box').html(`
                  <div class="text-center py-12 px-6 bg-surface-container-lowest rounded-xl shadow-sm my-2">
                    <span class="material-symbols-outlined text-[44px] text-outline-variant mb-2 block mx-auto">edit_note</span>
                    <h3 class="font-headline-sm text-[17px] font-bold text-on-surface mb-1">Belum ada postingan publik</h3>
                    <p class="font-body-sm text-secondary max-w-sm mx-auto mb-4 leading-relaxed">
                      Jadilah orang pertama yang membagikan pemikiran Anda di Sweeter!
                    </p>
                    <button type="button" onclick="$('#post-textarea').focus()" class="px-5 py-2 rounded-full bg-primary-container text-on-primary font-label-md text-label-md hover:bg-primary transition-all border-0 cursor-pointer shadow-sm">
                      Tulis Postingan
                    </button>
                  </div>
                `);
              }
            } else {
              $('#post-box').html(`
                <div class="has-text-centered has-text-grey py-6">
                  <p>Belum ada postingan.</p>
                </div>
              `);
            }
          }
          $('#load-more-container').addClass('hidden');
          return;
        }

        for (let i = 0; i < posts.length; i++) {
          $('#post-box').append(render_post_card(posts[i], isStitch));
        }

        if (window.feedHasMore) {
          $('#load-more-container').removeClass('hidden');
          $('#load-more-btn').prop('disabled', false).html('Load More');
        } else {
          $('#load-more-container').addClass('hidden');
        }
      }
    },
    error: function (xhr) {
      handle_ajax_error(xhr, 'Gagal memuat postingan.');
    },
    complete: function () {
      window.feedLoading = false;
      $('#feed-loading').addClass('hidden');
    }
  });
}

// --- Reaction System (Like / Stars / Thumbs) ---

function toggle_like(post_id, type) {
  let $a_like = $(`#${post_id} a[aria-label='heart']`);
  let $i_like = $a_like.find('i');

  if ($i_like.hasClass('fa-heart')) {
    $.ajax({
      type: 'POST',
      url: '/update_like',
      data: {
        post_id_give: post_id,
        type_give: type,
        action_give: 'unlike',
      },
      success: function (response) {
        $i_like.addClass('fa-heart-o').removeClass('fa-heart');
        $a_like.removeClass('text-primary font-bold');
        $a_like.find('span.like-num').text(num2str(response['count']));
      },
      error: function (xhr) {
        handle_ajax_error(xhr, 'Gagal memperbarui reaksi.');
      }
    });
  } else {
    $.ajax({
      type: 'POST',
      url: '/update_like',
      data: {
        post_id_give: post_id,
        type_give: type,
        action_give: 'like',
      },
      success: function (response) {
        $i_like.addClass('fa-heart').removeClass('fa-heart-o');
        $a_like.addClass('text-primary font-bold');
        $a_like.find('span.like-num').text(num2str(response['count']));
      },
      error: function (xhr) {
        handle_ajax_error(xhr, 'Gagal memperbarui reaksi.');
      }
    });
  }
}

function toggle_stars(post_id, type) {
  let $a_stars = $(`#${post_id} a[aria-label='stars']`);
  let $i_stars = $a_stars.find('i');

  if ($i_stars.hasClass('fa-star')) {
    $.ajax({
      type: 'POST',
      url: '/update_like',
      data: {
        post_id_give: post_id,
        type_give: type,
        action_give: 'unstars',
      },
      success: function (response) {
        $i_stars.addClass('fa-star-o').removeClass('fa-star');
        $a_stars.removeClass('text-primary font-bold');
        $a_stars.find('span.star-num').text(num2str(response['count_stars']));
      },
      error: function (xhr) {
        handle_ajax_error(xhr, 'Gagal memperbarui reaksi.');
      }
    });
  } else {
    $.ajax({
      type: 'POST',
      url: '/update_like',
      data: {
        post_id_give: post_id,
        type_give: type,
        action_give: 'stars',
      },
      success: function (response) {
        $i_stars.addClass('fa-star').removeClass('fa-star-o');
        $a_stars.addClass('text-primary font-bold');
        $a_stars.find('span.star-num').text(num2str(response['count_stars']));
      },
      error: function (xhr) {
        handle_ajax_error(xhr, 'Gagal memperbarui reaksi.');
      }
    });
  }
}

function toggle_thumbs(post_id, type) {
  let $a_thumbs = $(`#${post_id} a[aria-label='thumbs']`);
  let $i_thumbs = $a_thumbs.find('i');

  if ($i_thumbs.hasClass('fa-thumbs-up')) {
    $.ajax({
      type: 'POST',
      url: '/update_like',
      data: {
        post_id_give: post_id,
        type_give: type,
        action_give: 'unthumbs',
      },
      success: function (response) {
        $i_thumbs.addClass('fa-thumbs-o-up').removeClass('fa-thumbs-up');
        $a_thumbs.removeClass('text-primary font-bold');
        $a_thumbs.find('span.thumbs-num').text(num2str(response['count_thumbs']));
      },
      error: function (xhr) {
        handle_ajax_error(xhr, 'Gagal memperbarui reaksi.');
      }
    });
  } else {
    $.ajax({
      type: 'POST',
      url: '/update_like',
      data: {
        post_id_give: post_id,
        type_give: type,
        action_give: 'thumbs',
      },
      success: function (response) {
        $i_thumbs.addClass('fa-thumbs-up').removeClass('fa-thumbs-o-up');
        $a_thumbs.addClass('text-primary font-bold');
        $a_thumbs.find('span.thumbs-num').text(num2str(response['count_thumbs']));
      },
      error: function (xhr) {
        handle_ajax_error(xhr, 'Gagal memperbarui reaksi.');
      }
    });
  }
}

// ==========================================
// COMMENT & REPLY SYSTEM FUNCTIONS
// ==========================================

// --- Toggle & Load Comment Section ---

function toggle_comments(post_id) {
  let $section = $(`#comments-section-${post_id}`);
  if ($section.hasClass('is-hidden')) {
    $section.removeClass('is-hidden');
    let $list = $(`#comments-list-${post_id}`);
    if (!$list.attr('data-loaded')) {
      load_comments(post_id, true);
    }
  } else {
    $section.addClass('is-hidden');
  }
}

function load_comments(post_id, showLoading = true) {
  let $list = $(`#comments-list-${post_id}`);
  if (showLoading) {
    $list.html(`
      <div class="has-text-centered py-3 comment-loading">
        <span class="icon is-small has-text-grey"><i class="fa fa-spinner fa-spin"></i></span>
        <span class="is-size-7 has-text-grey ml-1">Memuat komentar...</span>
      </div>
    `);
  }

  $.ajax({
    type: 'GET',
    url: `/get_comments?post_id_give=${post_id}`,
    data: {},
    success: function (response) {
      $list.attr('data-loaded', 'true');
      if (response['result'] === 'success') {
        let comments = response['comments'] || [];
        if (comments.length === 0) {
          $list.html('<p class="has-text-grey-light is-size-7 has-text-centered py-2 empty-comment-msg">Belum ada komentar.</p>');
        } else {
          let tree = build_comment_tree(comments);
          let rendered_html = render_comment_nodes(tree, post_id, 0);
          $list.html(rendered_html);
        }
      } else {
        $list.html(`<div class="notification is-danger is-light is-size-7 p-2 mb-2">${escapeHtml(response['msg'] || 'Gagal memuat komentar.')}</div>`);
      }
    },
    error: function (xhr) {
      if (xhr.status === 401) {
        alert('Sesi Anda telah berakhir. Silakan login kembali.');
        window.location.href = '/login';
        return;
      }
      $list.html(`
        <div class="notification is-danger is-light is-size-7 p-2 mb-2">
          Gagal memuat komentar. <a class="has-text-weight-bold" onclick="load_comments('${post_id}', true)">Coba lagi</a>
        </div>
      `);
    }
  });
}

// --- Tree Hierarchy Construction & Rendering ---

function build_comment_tree(comments) {
  const map = {};
  const roots = [];

  // Inisialisasi setiap node dalam map
  comments.forEach(c => {
    map[c._id] = { ...c, children: [] };
  });

  // Hubungkan child ke parent
  comments.forEach(c => {
    const node = map[c._id];
    if (c.parent_comment_id && map[c.parent_comment_id] && c.parent_comment_id !== c._id) {
      node.parentUsername = map[c.parent_comment_id].username;
      map[c.parent_comment_id].children.push(node);
    } else {
      // Root comment atau fallback jika parent tidak ditemukan
      roots.push(node);
    }
  });

  return roots;
}

const COMMENT_REACTIONS = [
  { type: 'like', emoji: '❤️', label: 'Like' },
  { type: 'love', emoji: '🥰', label: 'Love' },
  { type: 'haha', emoji: '😂', label: 'Haha' },
  { type: 'wow', emoji: '😮', label: 'Wow' },
  { type: 'sad', emoji: '😢', label: 'Sad' },
  { type: 'angry', emoji: '😡', label: 'Angry' }
];
window.commentReactionCache = window.commentReactionCache || {};

function _get_comment_reaction_meta(type) {
  return COMMENT_REACTIONS.find(r => r.type === type) || null;
}

function _build_comment_reaction_summary_html(commentId, reactionCount, reactionCounts) {
  if (!reactionCount || reactionCount <= 0) {
    return '';
  }
  const counts = reactionCounts || {};
  const icons = COMMENT_REACTIONS
    .filter(r => (counts[r.type] || 0) > 0)
    .sort((a, b) => (counts[b.type] || 0) - (counts[a.type] || 0))
    .slice(0, 3)
    .map(r => `<span>${r.emoji}</span>`)
    .join('');
  return `
    <button type="button"
            class="comment-reaction-summary"
            onclick="open_comment_reactions_modal('${escapeHtml(commentId)}', event)"
            title="Lihat pengguna yang bereaksi">
      <span class="inline-flex items-center leading-none">${icons || '👍'}</span>
      <span class="font-semibold">${reactionCount}</span>
    </button>
  `;
}

function _render_comment_reaction_control(node, isStitch) {
  const cid = node._id;
  const rxCount = Number(node.reaction_count || 0);
  const rxCounts = node.reaction_counts || {};
  const myRx = node.my_reaction || null;

  window.commentReactionCache[cid] = {
    reaction_count: rxCount,
    reaction_counts: { ...rxCounts },
    my_reaction: myRx
  };

  const activeMeta = _get_comment_reaction_meta(myRx);
  const btnText = activeMeta
    ? `<span>${activeMeta.emoji}</span><span>${activeMeta.label}</span>`
    : `<i class="fa fa-smile-o ${isStitch ? 'text-[12px]' : ''}"></i><span>React</span>`;
  const activeClass = activeMeta ? 'is-active' : '';

  const optionsHtml = COMMENT_REACTIONS.map(r => {
    const sel = myRx === r.type ? 'is-selected' : '';
    return `<button type="button" class="comment-reaction-option ${sel}" title="${r.label}" aria-label="${r.label}" onclick="react_to_comment('${escapeHtml(cid)}', '${r.type}', event)">${r.emoji}</button>`;
  }).join('');

  const summaryHtml = _build_comment_reaction_summary_html(cid, rxCount, rxCounts);
  const triggerCls = isStitch
    ? `hover:text-primary transition-colors font-medium cursor-pointer border-0 bg-transparent p-0 text-inherit flex items-center gap-1 text-[12px] comment-reaction-btn ${activeClass}`
    : `level-item is-size-7 has-text-grey comment-reaction-btn ${activeClass}`;

  return `
    <div class="comment-reaction-wrap mr-2" id="comment-reaction-wrap-${escapeHtml(cid)}">
      <button type="button"
              id="comment-reaction-btn-${escapeHtml(cid)}"
              class="${triggerCls}"
              onclick="toggle_comment_reaction_picker('${escapeHtml(cid)}', event)">
        ${btnText}
      </button>
      <div class="comment-reaction-picker" role="menu" aria-label="Pilih reaksi komentar">
        ${optionsHtml}
      </div>
    </div>
    <span id="comment-reaction-summary-${escapeHtml(cid)}" class="inline-flex items-center mr-2">${summaryHtml}</span>
  `;
}

function _update_comment_reaction_dom(commentId, state) {
  const $btn = $(`#comment-reaction-btn-${commentId}`);
  const $wrap = $(`#comment-reaction-wrap-${commentId}`);
  const $summary = $(`#comment-reaction-summary-${commentId}`);
  const isStitch = $('body').hasClass('bg-background');
  const activeMeta = _get_comment_reaction_meta(state.my_reaction);

  if (activeMeta) {
    $btn.addClass('is-active').html(`<span>${activeMeta.emoji}</span><span>${activeMeta.label}</span>`);
  } else {
    $btn.removeClass('is-active').html(`<i class="fa fa-smile-o ${isStitch ? 'text-[12px]' : ''}"></i><span>React</span>`);
  }

  $wrap.find('.comment-reaction-option').removeClass('is-selected');
  if (state.my_reaction) {
    $wrap.find(`.comment-reaction-option[aria-label="${activeMeta ? activeMeta.label : ''}"]`).addClass('is-selected');
  }
  $summary.html(_build_comment_reaction_summary_html(commentId, state.reaction_count, state.reaction_counts));
}

function toggle_comment_reaction_picker(commentId, event) {
  if (event) event.stopPropagation();
  const $wrap = $(`#comment-reaction-wrap-${commentId}`);
  const wasOpen = $wrap.hasClass('is-open');
  $('.comment-reaction-wrap.is-open').removeClass('is-open');
  if (!wasOpen) {
    $wrap.addClass('is-open');
  }
}

$(document).on('click', function (e) {
  if (!$(e.target).closest('.comment-reaction-wrap').length) {
    $('.comment-reaction-wrap.is-open').removeClass('is-open');
  }
});

function react_to_comment(commentId, reactionType, event) {
  if (event) event.stopPropagation();
  $(`#comment-reaction-wrap-${commentId}`).removeClass('is-open');

  const prev = window.commentReactionCache[commentId]
    ? { reaction_count: window.commentReactionCache[commentId].reaction_count, reaction_counts: { ...(window.commentReactionCache[commentId].reaction_counts || {}) }, my_reaction: window.commentReactionCache[commentId].my_reaction }
    : { reaction_count: 0, reaction_counts: {}, my_reaction: null };

  // Optimistic update dengan rollback aman jika request gagal
  const next = {
    reaction_count: prev.reaction_count,
    reaction_counts: { ...prev.reaction_counts },
    my_reaction: prev.my_reaction
  };
  if (prev.my_reaction === reactionType) {
    next.my_reaction = null;
    next.reaction_count = Math.max(0, next.reaction_count - 1);
    if (next.reaction_counts[reactionType]) {
      next.reaction_counts[reactionType] = Math.max(0, next.reaction_counts[reactionType] - 1);
      if (next.reaction_counts[reactionType] === 0) delete next.reaction_counts[reactionType];
    }
  } else {
    if (prev.my_reaction) {
      if (next.reaction_counts[prev.my_reaction]) {
        next.reaction_counts[prev.my_reaction] = Math.max(0, next.reaction_counts[prev.my_reaction] - 1);
        if (next.reaction_counts[prev.my_reaction] === 0) delete next.reaction_counts[prev.my_reaction];
      }
    } else {
      next.reaction_count += 1;
    }
    next.my_reaction = reactionType;
    next.reaction_counts[reactionType] = (next.reaction_counts[reactionType] || 0) + 1;
  }

  window.commentReactionCache[commentId] = next;
  _update_comment_reaction_dom(commentId, next);

  $.ajax({
    type: 'POST',
    url: `/api/comments/${encodeURIComponent(commentId)}/reactions`,
    contentType: 'application/json',
    data: JSON.stringify({ reaction_type: reactionType }),
    success: function (res) {
      if (res && res.result === 'success') {
        const authoritative = {
          reaction_count: Number(res.reaction_count || 0),
          reaction_counts: res.reaction_counts || {},
          my_reaction: res.my_reaction || null
        };
        window.commentReactionCache[commentId] = authoritative;
        _update_comment_reaction_dom(commentId, authoritative);
      } else {
        window.commentReactionCache[commentId] = prev;
        _update_comment_reaction_dom(commentId, prev);
      }
    },
    error: function (xhr) {
      window.commentReactionCache[commentId] = prev;
      _update_comment_reaction_dom(commentId, prev);
      handle_ajax_error(xhr, 'Gagal memperbarui reaksi komentar.');
    }
  });
}

function _ensure_comment_reactions_modal_dom() {
  if ($('#sweeter-comment-reactions-modal').length) return;
  $('body').append(`
    <div id="sweeter-comment-reactions-modal" class="hidden fixed inset-0 z-50 flex items-center justify-center bg-black/50 backdrop-blur-sm p-4" onclick="if(event.target===this) close_comment_reactions_modal()">
      <div class="bg-surface-container-lowest w-full max-w-md rounded-2xl shadow-2xl overflow-hidden max-h-[80vh] flex flex-col border border-outline-variant/30" style="background:#fff;">
        <div class="px-5 py-3.5 border-b border-surface-container flex items-center justify-between">
          <h3 class="font-headline-sm text-base font-bold text-on-surface m-0">Reaksi Komentar</h3>
          <button type="button" onclick="close_comment_reactions_modal()" class="w-8 h-8 rounded-full hover:bg-surface-container flex items-center justify-center border-0 bg-transparent cursor-pointer text-on-surface-variant" aria-label="Tutup">
            <span class="material-symbols-outlined text-[20px]">close</span>
          </button>
        </div>
        <div id="comment-reactions-modal-tabs" class="px-4 py-2 border-b border-surface-container flex items-center gap-1.5 overflow-x-auto"></div>
        <div id="comment-reactions-modal-body" class="p-4 overflow-y-auto flex-1 flex flex-col gap-2.5"></div>
      </div>
    </div>
  `);
}

function close_comment_reactions_modal() {
  $('#sweeter-comment-reactions-modal').addClass('hidden');
}

function open_comment_reactions_modal(commentId, event, filterType = '') {
  if (event && typeof event.stopPropagation === 'function') event.stopPropagation();
  _ensure_comment_reactions_modal_dom();
  $('#sweeter-comment-reactions-modal').removeClass('hidden');
  $('#comment-reactions-modal-body').html('<div class="text-center py-6 text-on-surface-variant font-body-sm"><i class="fa fa-spinner fa-spin mr-2"></i>Memuat daftar reaksi...</div>');

  const typeParam = filterType ? `?type=${encodeURIComponent(filterType)}` : '';
  $.ajax({
    type: 'GET',
    url: `/api/comments/${encodeURIComponent(commentId)}/reactions/users${typeParam}`,
    success: function (res) {
      if (!res || res.result !== 'success') return;
      const counts = res.reaction_counts || {};
      const total = res.reaction_count || 0;

      let tabsHtml = `<button type="button" onclick="open_comment_reactions_modal('${escapeHtml(commentId)}', null, '')" class="px-3 py-1 rounded-full text-xs font-semibold border-0 cursor-pointer ${!filterType ? 'bg-primary-container text-on-primary' : 'bg-surface-container text-on-surface-variant'}">Semua (${total})</button>`;
      COMMENT_REACTIONS.forEach(r => {
        const cnt = counts[r.type] || 0;
        if (cnt > 0) {
          const active = filterType === r.type ? 'bg-primary-container text-on-primary' : 'bg-surface-container text-on-surface-variant';
          tabsHtml += `<button type="button" onclick="open_comment_reactions_modal('${escapeHtml(commentId)}', null, '${r.type}')" class="px-3 py-1 rounded-full text-xs font-semibold border-0 cursor-pointer ${active}">${r.emoji} ${cnt}</button>`;
        }
      });
      $('#comment-reactions-modal-tabs').html(tabsHtml);

      const users = res.users || [];
      if (!users.length) {
        $('#comment-reactions-modal-body').html('<div class="text-center py-6 text-on-surface-variant font-body-sm">Belum ada reaksi pada kategori ini.</div>');
        return;
      }
      let listHtml = '';
      users.forEach(u => {
        const rxMeta = _get_comment_reaction_meta(u.reaction_type);
        listHtml += `
          <a href="/user/${encodeURIComponent(u.username)}" class="flex items-center justify-between gap-3 p-2 rounded-xl hover:bg-surface-container-low transition-colors no-underline text-inherit">
            <div class="flex items-center gap-3 min-w-0">
              <img src="${sanitizeAvatarUrl(u.profile_pic_real)}" alt="${escapeHtml(u.profile_name)}" class="w-9 h-9 rounded-full object-cover shrink-0"/>
              <div class="min-w-0">
                <div class="font-label-md text-sm font-semibold text-on-surface truncate">${escapeHtml(u.profile_name)}</div>
                <div class="font-caption text-xs text-on-surface-variant truncate">@${escapeHtml(u.username)}</div>
              </div>
            </div>
            <span class="text-lg shrink-0" title="${rxMeta ? rxMeta.label : ''}">${rxMeta ? rxMeta.emoji : ''}</span>
          </a>
        `;
      });
      $('#comment-reactions-modal-body').html(listHtml);
    },
    error: function (xhr) {
      handle_ajax_error(xhr, 'Gagal memuat daftar reaksi komentar.');
      close_comment_reactions_modal();
    }
  });
}

function render_comment_nodes(nodes, post_id, depth) {
  let html = '';
  nodes.forEach(node => {
    let time_str = time2str(new Date(node.created_at));
    let is_deleted = Boolean(node.is_deleted);
    let is_mine = Boolean(node.is_mine);
    let avatar_src = sanitizeAvatarUrl(node.profile_pic_real);

    // Batasi indentasi visual maksimal depth 2 agar layout mobile tetap proporsional
    let depth_class = depth === 0 ? 'comment-root' : (depth === 1 ? 'comment-reply-depth-1' : 'comment-reply-depth-2');

    let reply_context_html = '';
    if (node.parent_comment_id && node.parentUsername) {
      reply_context_html = `<span class="reply-context has-text-grey is-size-7"><i class="fa fa-reply fa-flip-horizontal mr-1"></i>membalas <strong>@${escapeHtml(node.parentUsername)}</strong></span><br/>`;
    }

    let content_html = '';
    if (is_deleted) {
      if (node.deleted_by_moderator) {
        const modReasonNote = node.moderation_reason ? ` (Alasan: ${escapeHtml(node.moderation_reason)})` : '';
        content_html = `<span class="comment-deleted-text has-text-grey-light is-italic is-size-7">[Komentar ini dihapus oleh moderator komunitas${modReasonNote}]</span>`;
      } else {
        content_html = `<span class="comment-deleted-text has-text-grey-light is-italic is-size-7">[Komentar ini telah dihapus oleh pengguna]</span>`;
      }
    } else {
      content_html = `<span class="comment-content-text">${escapeHtml(node.content)}</span>`;
    }

    let isStitch = $('body').hasClass('bg-background');
    let canModComment = Boolean(node.can_moderate);

    let actions_html = '';
    if (!is_deleted) {
      actions_html += _render_comment_reaction_control(node, false);
      actions_html += `
        <a class="level-item is-sparta btn-action-reply is-size-7" data-username="${escapeHtml(node.username)}" onclick="open_reply_form(this, '${post_id}', '${node._id}')">
          <span class="icon is-small"><i class="fa fa-reply"></i></span>&nbsp;<span>Reply</span>
        </a>
      `;
      if (is_mine) {
        actions_html += `
          <a class="level-item has-text-danger btn-action-delete is-size-7" onclick="delete_comment('${post_id}', '${node._id}')">
            <span class="icon is-small"><i class="fa fa-trash"></i></span>&nbsp;<span>Delete</span>
          </a>
        `;
      } else {
        if (canModComment) {
          actions_html += `
            <a class="level-item has-text-danger btn-action-mod-delete is-size-7" onclick="confirm_mod_delete_comment('${post_id}', '${node._id}')">
              <span class="icon is-small"><i class="fa fa-shield"></i></span>&nbsp;<span>Hapus (Mod)</span>
            </a>
          `;
        }
        actions_html += `
          <a class="level-item has-text-grey btn-action-report is-size-7" onclick="open_report_modal('comment', '${node._id}', '${escapeHtml(node.username)}')">
            <span class="icon is-small"><i class="fa fa-flag"></i></span>&nbsp;<span>Report</span>
          </a>
        `;
      }
    }

    let children_html = '';
    if (node.children && node.children.length > 0) {
      children_html = `<div class="comment-children">${render_comment_nodes(node.children, post_id, depth + 1)}</div>`;
    }

    if (isStitch) {
      let stitch_actions = '';
      if (!is_deleted) {
        stitch_actions += _render_comment_reaction_control(node, true);
        stitch_actions += `
          <button class="hover:text-primary transition-colors font-medium cursor-pointer border-0 bg-transparent p-0 text-inherit flex items-center gap-1 btn-action-reply text-[12px]" data-username="${escapeHtml(node.username)}" onclick="open_reply_form(this, '${post_id}', '${node._id}')">
            <i class="fa fa-reply text-[10px]"></i><span>Reply</span>
          </button>
        `;
        if (is_mine) {
          stitch_actions += `
            <button class="text-error hover:underline transition-colors font-medium cursor-pointer border-0 bg-transparent p-0 flex items-center gap-1 btn-action-delete text-[12px] ml-3" onclick="delete_comment('${post_id}', '${node._id}')">
              <i class="fa fa-trash text-[10px]"></i><span>Delete</span>
            </button>
          `;
        } else {
          if (canModComment) {
            stitch_actions += `
              <button class="text-error hover:underline transition-colors font-medium cursor-pointer border-0 bg-transparent p-0 flex items-center gap-1 btn-action-mod-delete text-[12px] ml-3" onclick="confirm_mod_delete_comment('${post_id}', '${node._id}')">
                <i class="fa fa-shield text-[10px]"></i><span>Hapus (Mod)</span>
              </button>
            `;
          }
          stitch_actions += `
            <button class="hover:text-primary transition-colors font-medium cursor-pointer border-0 bg-transparent p-0 text-on-surface-variant flex items-center gap-1 btn-action-report text-[12px] ml-3" onclick="open_report_modal('comment', '${node._id}', '${escapeHtml(node.username)}')">
              <i class="fa fa-flag text-[10px]"></i><span>Report</span>
            </button>
          `;
        }
      }

      html += `
      <div class="flex items-start gap-space-sm comment-item ${depth_class} pt-2 mt-2" id="comment-${node._id}">
        <a href="/user/${encodeURIComponent(node.username)}" class="shrink-0">
          <img class="w-8 h-8 rounded-full object-cover shrink-0 comment-avatar" src="${avatar_src}" alt="${escapeHtml(node.profile_name)}" onerror="this.src='/static/profile_pics/profile_placeholder.png'"/>
        </a>
        <div class="flex-1 min-w-0">
          <div class="flex items-center gap-space-xs flex-wrap">
            <a href="/user/${encodeURIComponent(node.username)}" class="font-label-sm text-label-sm font-semibold text-on-surface hover:underline no-underline text-inherit">${escapeHtml(node.profile_name)}</a>
            <span class="font-caption text-caption text-on-surface-variant">@${escapeHtml(node.username)} · ${time_str}</span>
          </div>
          ${reply_context_html ? `<div class="font-caption text-caption text-on-surface-variant mt-0.5">${reply_context_html}</div>` : ''}
          <div class="font-body-sm text-body-sm text-on-surface mt-0.5 leading-relaxed comment-content-box">
            ${content_html}
          </div>
          ${stitch_actions ? `<div class="flex items-center gap-space-md mt-1 text-on-surface-variant font-label-sm text-label-sm comment-actions">${stitch_actions}</div>` : ''}
          <div class="reply-form-container" id="reply-form-${node._id}"></div>
          ${children_html}
        </div>
      </div>
      `;
    } else {
      html += `
      <article class="media comment-item ${depth_class}" id="comment-${node._id}">
        <figure class="media-left">
          <a class="image is-24x24" href="/user/${encodeURIComponent(node.username)}">
            <img class="is-rounded comment-avatar" src="${avatar_src}" alt="${escapeHtml(node.profile_name)}">
          </a>
        </figure>
        <div class="media-content">
          <div class="content comment-content-box mb-1">
            <p class="mb-1">
              <strong class="is-size-7">${escapeHtml(node.profile_name)}</strong>
              <small class="is-size-7 has-text-grey">@${escapeHtml(node.username)}</small>
              <small class="is-size-7 has-text-grey-light ml-1">${time_str}</small>
              <br/>
              ${reply_context_html}
              ${content_html}
            </p>
          </div>
          ${actions_html ? `<nav class="level is-mobile comment-actions mb-1"><div class="level-left">${actions_html}</div></nav>` : ''}
          <div class="reply-form-container" id="reply-form-${node._id}"></div>
          ${children_html}
        </div>
      </article>
      `;
    }
  });
  return html;
}

// --- Reply Form Handling ---

function open_reply_form(buttonElement, post_id, comment_id) {
  let $container = $(`#reply-form-${comment_id}`);
  if ($container.children().length > 0) {
    $container.empty();
    return;
  }
  // Tutup form reply lain pada postingan yang sama agar tidak menumpuk
  $(`#comments-section-${post_id} .reply-form-container`).empty();

  let targetUsername = $(buttonElement).data('username') || '';

  let isStitch = $('body').hasClass('bg-background');
  let form_html = '';

  if (isStitch) {
    form_html = `
    <div class="p-3 my-2 bg-surface-container-lowest rounded-lg border border-outline-variant/40 reply-box shadow-sm">
      <div class="flex justify-between items-center mb-1">
        <span class="text-on-surface-variant font-caption text-caption">Membalas <strong class="text-primary font-semibold">@${escapeHtml(targetUsername)}</strong></span>
        <button class="text-on-surface-variant hover:text-on-surface text-caption font-bold border-0 bg-transparent cursor-pointer p-0" onclick="close_reply_form('${comment_id}')" title="Batal">✕</button>
      </div>
      <div class="mb-2">
        <input class="w-full bg-surface-container-low rounded-lg p-2 font-body-sm text-body-sm text-on-surface placeholder:text-on-surface-variant focus:outline-none focus:ring-1 focus:ring-primary-container reply-input" id="input-reply-${comment_id}" type="text" placeholder="Tulis balasan Anda..." maxlength="2000" onkeydown="if(event.key==='Enter'){submit_reply('${post_id}', '${comment_id}');}" />
      </div>
      <div class="flex justify-end gap-2">
        <button class="px-3 py-1 rounded-full bg-surface-container text-on-surface font-label-sm text-label-sm hover:bg-surface-container-high transition-all border-0 cursor-pointer" onclick="close_reply_form('${comment_id}')">Batal</button>
        <button class="px-3 py-1 rounded-full bg-primary-container text-on-primary font-label-sm text-label-sm hover:bg-primary shadow-sm transition-all btn-submit-reply border-0 cursor-pointer flex items-center gap-1" onclick="submit_reply('${post_id}', '${comment_id}')">
          <i class="fa fa-paper-plane text-[10px]"></i><span>Kirim</span>
        </button>
      </div>
    </div>
    `;
  } else {
    form_html = `
    <div class="box is-shadowless p-2 my-2 reply-box">
      <div class="is-flex is-justify-content-space-between is-align-items-center mb-1">
        <small class="has-text-grey is-size-7">Membalas <strong class="is-sparta">@${escapeHtml(targetUsername)}</strong></small>
        <button class="delete is-small" onclick="close_reply_form('${comment_id}')" title="Batal"></button>
      </div>
      <div class="field mb-2">
        <div class="control">
          <input class="input is-small is-rounded reply-input" id="input-reply-${comment_id}" type="text" placeholder="Tulis balasan Anda..." maxlength="2000" onkeydown="if(event.key==='Enter'){submit_reply('${post_id}', '${comment_id}');}" />
        </div>
      </div>
      <div class="field is-grouped is-grouped-right mb-0">
        <div class="control">
          <button class="button is-small is-light is-rounded" onclick="close_reply_form('${comment_id}')">Batal</button>
        </div>
        <div class="control">
          <button class="button is-small is-sparta is-rounded btn-submit-reply" onclick="submit_reply('${post_id}', '${comment_id}')">
            <span class="icon is-small"><i class="fa fa-paper-plane"></i></span>
            <span>Kirim</span>
          </button>
        </div>
      </div>
    </div>
    `;
  }

  $container.html(form_html);
  $(`#input-reply-${comment_id}`).focus();
}

function close_reply_form(comment_id) {
  $(`#reply-form-${comment_id}`).empty();
}

// --- Submit Comment & Reply ---

function submit_comment(post_id) {
  let $input = $(`#input-comment-${post_id}`);
  let content = $input.val().trim();
  let $btn = $(`#comments-section-${post_id} .btn-submit-comment`);

  if (!content) {
    alert('Komentar tidak boleh kosong!');
    $input.focus();
    return;
  }
  if (content.length > 2000) {
    alert('Panjang komentar maksimal 2.000 karakter!');
    return;
  }

  if ($btn.hasClass('is-loading')) return;
  $btn.addClass('is-loading').prop('disabled', true);

  $.ajax({
    type: 'POST',
    url: '/create_comment',
    data: {
      post_id_give: post_id,
      content_give: content,
      parent_comment_id_give: ''
    },
    success: function (response) {
      if (response['result'] === 'success') {
        $input.val('');
        update_comment_counter(post_id, 1);
        load_comments(post_id, false);
      } else {
        alert(response['msg'] || 'Gagal mengirim komentar.');
      }
    },
    error: function (xhr) {
      handle_ajax_error(xhr, 'Gagal mengirim komentar.');
    },
    complete: function () {
      $btn.removeClass('is-loading').prop('disabled', false);
    }
  });
}

function submit_reply(post_id, parent_comment_id) {
  let $input = $(`#input-reply-${parent_comment_id}`);
  let content = $input.val().trim();
  let $btn = $(`#reply-form-${parent_comment_id} .btn-submit-reply`);

  if (!content) {
    alert('Balasan tidak boleh kosong!');
    $input.focus();
    return;
  }
  if (content.length > 2000) {
    alert('Panjang balasan maksimal 2.000 karakter!');
    return;
  }

  if ($btn.hasClass('is-loading')) return;
  $btn.addClass('is-loading').prop('disabled', true);

  $.ajax({
    type: 'POST',
    url: '/create_comment',
    data: {
      post_id_give: post_id,
      content_give: content,
      parent_comment_id_give: parent_comment_id
    },
    success: function (response) {
      if (response['result'] === 'success') {
        close_reply_form(parent_comment_id);
        update_comment_counter(post_id, 1);
        load_comments(post_id, false);
      } else {
        alert(response['msg'] || 'Gagal mengirim balasan.');
      }
    },
    error: function (xhr) {
      handle_ajax_error(xhr, 'Gagal mengirim balasan.');
    },
    complete: function () {
      $btn.removeClass('is-loading').prop('disabled', false);
    }
  });
}

// --- Delete Comment ---

function delete_comment(post_id, comment_id) {
  if (!confirm('Apakah Anda yakin ingin menghapus komentar ini?')) {
    return;
  }

  $.ajax({
    type: 'POST',
    url: '/delete_comment',
    data: {
      comment_id_give: comment_id
    },
    success: function (response) {
      if (response['result'] === 'success') {
        // Refresh list komentar (tanpa loading spinner)
        // Counter TIDAK dikurangi karena backend soft delete tetap menghitungnya
        load_comments(post_id, false);
      } else {
        alert(response['msg'] || 'Gagal menghapus komentar.');
      }
    },
    error: function (xhr) {
      handle_ajax_error(xhr, 'Gagal menghapus komentar.');
    }
  });
}

// --- Comment Counter Update ---

function update_comment_counter(post_id, delta) {
  let $counter = $(`#${post_id} .comment-num`);
  if ($counter.length > 0) {
    let current = parseInt($counter.attr('data-count') || '0', 10);
    let updated = Math.max(0, current + delta);
    $counter.attr('data-count', updated);
    $counter.text(updated > 0 ? num2str(updated) : '0');
  }
}

// ==========================================
// FOLLOW & UNFOLLOW SYSTEM FUNCTIONS (SWEETER V2)
// ==========================================

function toggle_follow(target_username, btnSelector, countSelector) {
  let $btn = btnSelector ? $(btnSelector) : $('#follow-btn');
  let $count = countSelector ? $(countSelector) : $('#follower-count-display');

  if (!$btn.length || !target_username) return;

  if ($btn.attr('data-requested') === 'true') {
    cancel_follow_request_ui(target_username, btnSelector);
    return;
  }

  let isFollowing = $btn.attr('data-following') === 'true';
  let endpoint = isFollowing ? '/api/unfollow' : '/api/follow';

  $btn.prop('disabled', true).addClass('opacity-75');

  $.ajax({
    type: 'POST',
    url: endpoint,
    data: {
      target_username_give: target_username
    },
    success: function (res) {
      if (res.result === 'success') {
        let nowFollowing = Boolean(res.is_following);
        let isRequested = Boolean(res.is_requested);
        $btn.attr('data-following', nowFollowing ? 'true' : 'false');
        $btn.attr('data-requested', isRequested ? 'true' : 'false');

        if (isRequested) {
          $btn.removeClass('bg-primary-container text-on-primary hover:bg-primary border-0')
            .addClass('bg-surface-container-high text-on-surface border border-outline-variant group hover:bg-error-container hover:text-on-error-container')
            .html('<span class="group-hover:hidden flex items-center gap-1"><span class="material-symbols-outlined text-[16px]">schedule</span> Requested</span><span class="hidden group-hover:inline">Cancel Request</span>');
        } else if (nowFollowing) {
          $btn.removeClass('bg-primary-container text-on-primary hover:bg-primary border-0')
            .addClass('bg-surface-container-high text-on-surface border border-outline-variant group hover:bg-error-container hover:text-on-error-container')
            .html('<span class="group-hover:hidden">Following</span><span class="hidden group-hover:inline">Unfollow</span>');
        } else {
          $btn.removeClass('bg-surface-container-high text-on-surface border border-outline-variant group hover:bg-error-container hover:text-on-error-container')
            .addClass('bg-primary-container text-on-primary hover:bg-primary border-0')
            .html('Follow');
        }

        if ($count.length && res.follower_count !== undefined) {
          $count.text(res.follower_count);
        }
      } else {
        alert(res.msg || 'Aksi follow/unfollow gagal.');
      }
    },
    error: function (xhr) {
      handle_ajax_error(xhr, 'Gagal memproses aksi follow/unfollow.');
    },
    complete: function () {
      $btn.prop('disabled', false).removeClass('opacity-75');
    }
  });
}

// ==========================================
// BOOKMARKS & POST MANAGEMENT (SWEETER V2)
// ==========================================

function render_empty_bookmarks() {
  $('#post-box').html(`
    <div class="text-center py-12 px-6 bg-surface-container-lowest rounded-xl shadow-sm my-2" id="bookmarks-empty-state">
      <span class="material-symbols-outlined text-[44px] text-outline-variant mb-2 block mx-auto">bookmark_border</span>
      <h3 class="font-headline-sm text-[17px] font-bold text-on-surface mb-1">Belum ada postingan tersimpan</h3>
      <p class="font-body-sm text-secondary max-w-sm mx-auto mb-4 leading-relaxed">
        Simpan postingan menarik dengan menekan ikon bookmark untuk dibaca kembali nanti.
      </p>
      <a href="/" class="inline-block px-5 py-2 rounded-full bg-primary-container text-on-primary font-label-md text-label-md hover:bg-primary transition-all border-0 cursor-pointer shadow-sm no-underline">
        Jelajahi Beranda
      </a>
    </div>
  `);
}

function load_bookmarks(cursor, append = false) {
  if (window.bookmarksLoading) return;
  window.bookmarksLoading = true;

  let isStitch = $('body').hasClass('bg-background');

  if (append) {
    $('#feed-loading').removeClass('hidden');
    $('#load-more-btn').prop('disabled', true).html('<i class="fa fa-spinner fa-spin mr-1"></i> Memuat...');
  } else {
    $('#load-more-container').addClass('hidden');
    if (isStitch) {
      $('#post-box').html(`
        <div class="text-center text-on-surface-variant py-8 font-body-sm">
          <i class="fa fa-spinner fa-spin text-xl text-primary mr-2"></i> Memuat postingan tersimpan…
        </div>
      `);
    } else {
      $('#post-box').html(`
        <div class="has-text-centered py-6">
          <span class="icon"><i class="fa fa-spinner fa-spin"></i></span>
          <p class="has-text-grey is-size-7 mt-1">Memuat postingan tersimpan...</p>
        </div>
      `);
    }
  }

  let requestUrl = window.activeBookmarkCollectionId
    ? `/api/bookmark-collections/${encodeURIComponent(window.activeBookmarkCollectionId)}/posts?limit=20`
    : '/api/bookmarks?limit=20';
  if (cursor) {
    requestUrl += `&cursor=${encodeURIComponent(cursor)}`;
  }
  const searchQ = ($('#bookmarks-search-input').val() || '').trim();
  if (searchQ) {
    requestUrl += `&q=${encodeURIComponent(searchQ)}`;
  }

  $.ajax({
    type: 'GET',
    url: requestUrl,
    success: function (response) {
      if (response['result'] === 'success') {
        let posts = response['posts'] || [];
        window.bookmarksNextCursor = response['next_cursor'];
        window.bookmarksHasMore = Boolean(response['has_more']);

        if (!append) {
          $('#post-box').empty();
        }

        if (!posts || posts.length === 0) {
          if (!append) {
            render_empty_bookmarks();
          }
          $('#load-more-container').addClass('hidden');
          return;
        }

        for (let i = 0; i < posts.length; i++) {
          $('#post-box').append(render_post_card(posts[i], isStitch));
        }

        if (window.bookmarksHasMore) {
          $('#load-more-container').removeClass('hidden');
          $('#load-more-btn').prop('disabled', false).html('Load More');
        } else {
          $('#load-more-container').addClass('hidden');
        }
      } else {
        handle_ajax_error(null, response['msg'] || 'Gagal memuat bookmark.');
      }
    },
    error: function (xhr) {
      handle_ajax_error(xhr, 'Gagal memuat postingan tersimpan.');
    },
    complete: function () {
      window.bookmarksLoading = false;
      $('#feed-loading').addClass('hidden');
    }
  });
}

function toggle_bookmark(post_id) {
  let $icon = $(`#bookmark-icon-${post_id}`);
  let $btn = $(`#${post_id} a[aria-label='bookmark']`);
  let isBookmarked = $icon.hasClass('fa-bookmark');
  let endpoint = isBookmarked ? `/api/posts/${encodeURIComponent(post_id)}/unbookmark` : `/api/posts/${encodeURIComponent(post_id)}/bookmark`;

  $.ajax({
    type: 'POST',
    url: endpoint,
    data: {
      post_id_give: post_id
    },
    success: function (res) {
      if (res.result === 'success' || (res.result === 'fail' && res.msg === 'Post already bookmarked')) {
        let nowBookmarked = Boolean(res.is_bookmarked);
        if (nowBookmarked) {
          $icon.removeClass('fa-bookmark-o').addClass('fa-bookmark text-primary');
          $btn.addClass('text-primary font-bold has-text-primary');
        } else {
          $icon.removeClass('fa-bookmark text-primary').addClass('fa-bookmark-o');
          $btn.removeClass('text-primary font-bold has-text-primary');

          if (window.location.pathname.startsWith('/bookmarks')) {
            $(`#${post_id}`).fadeOut(300, function () {
              $(this).remove();
              let remaining = $('#post-box > article, #post-box > .box').length;
              if (remaining === 0) {
                render_empty_bookmarks();
                $('#load-more-container').addClass('hidden');
              }
            });
            let $counter = $('#bookmark-count-display');
            if ($counter.length) {
              let count = parseInt($counter.text() || '0', 10);
              $counter.text(Math.max(0, count - 1));
            }
          }
        }
      } else {
        alert(res.msg || 'Gagal mengubah status bookmark.');
      }
    },
    error: function (xhr) {
      handle_ajax_error(xhr, 'Gagal mengubah status bookmark.');
    }
  });
}

window.editPostImageState = window.editPostImageState || {};

function _clear_edit_image_previews(post_id) {
  const state = window.editPostImageState[post_id];
  if (state && Array.isArray(state.newItems)) {
    state.newItems.forEach(item => {
      if (item.objectUrl) {
        try { URL.revokeObjectURL(item.objectUrl); } catch (e) { }
      }
    });
  }
  delete window.editPostImageState[post_id];
}

function render_edit_images_preview(post_id) {
  const state = window.editPostImageState[post_id];
  const $container = $(`#edit-images-section-${post_id}`);
  if (!$container.length || !state) return;

  const total = state.kept.length + state.newItems.length;
  if (total === 0) {
    $container.empty();
    return;
  }

  let html = `<div class="composer-preview-grid">`;
  state.kept.forEach((img, idx) => {
    const safeUrl = escapeHtml(sanitizePostImageUrl(img.url));
    html += `
      <div class="composer-preview-item">
        <img src="${safeUrl}" alt="Gambar tersimpan ${idx + 1}"/>
        <button type="button" class="composer-preview-remove" onclick="remove_edit_kept_image('${post_id}', '${escapeHtml(img.filename)}')" title="Hapus gambar">&times;</button>
      </div>
    `;
  });
  state.newItems.forEach((item) => {
    html += `
      <div class="composer-preview-item">
        <img src="${item.objectUrl}" alt="Gambar baru"/>
        <button type="button" class="composer-preview-remove" onclick="remove_edit_new_image('${post_id}', '${item.id}')" title="Hapus gambar">&times;</button>
      </div>
    `;
  });
  html += `</div><p class="font-caption text-caption text-on-surface-variant mt-1 mb-0">${total} / 4 gambar</p>`;
  $container.html(html);
}

function remove_edit_kept_image(post_id, filename) {
  const state = window.editPostImageState[post_id];
  if (!state) return;
  state.kept = state.kept.filter(img => img.filename !== filename);
  render_edit_images_preview(post_id);
}

function remove_edit_new_image(post_id, itemId) {
  const state = window.editPostImageState[post_id];
  if (!state) return;
  const target = state.newItems.find(x => x.id === itemId);
  if (target && target.objectUrl) {
    try { URL.revokeObjectURL(target.objectUrl); } catch (e) { }
  }
  state.newItems = state.newItems.filter(x => x.id !== itemId);
  render_edit_images_preview(post_id);
}

function handle_edit_image_select(post_id, inputEl) {
  const files = Array.from(inputEl.files || []);
  inputEl.value = '';
  if (!files.length) return;

  const state = window.editPostImageState[post_id];
  if (!state) return;

  const maxCount = 4;
  const maxBytes = 5 * 1024 * 1024;
  const allowedExts = ['jpg', 'jpeg', 'png', 'webp'];
  const allowedMimes = ['image/jpeg', 'image/png', 'image/webp'];

  for (let i = 0; i < files.length; i++) {
    const f = files[i];
    if (state.kept.length + state.newItems.length >= maxCount) {
      alert(`Maksimal ${maxCount} gambar dalam satu postingan.`);
      break;
    }
    const ext = (f.name.split('.').pop() || '').toLowerCase();
    if (!allowedExts.includes(ext) || (f.type && !allowedMimes.includes(f.type))) {
      alert(`Format "${f.name}" tidak didukung. Gunakan JPG, JPEG, PNG, atau WebP.`);
      continue;
    }
    if (f.size <= 0 || f.size > maxBytes) {
      alert(`Ukuran "${f.name}" tidak valid (maksimal 5 MB, tidak boleh kosong).`);
      continue;
    }
    state.newItems.push({
      id: 'edit_' + Date.now() + '_' + Math.random().toString(36).slice(2, 8),
      file: f,
      objectUrl: URL.createObjectURL(f)
    });
  }
  render_edit_images_preview(post_id);
}

function _set_edit_feedback(post_id, msg) {
  const $fb = $(`#edit-feedback-${post_id}`);
  if (!$fb.length) {
    if (msg) alert(msg);
    return;
  }
  if (msg) {
    $fb.text(msg).removeClass('hidden is-hidden').show();
  } else {
    $fb.text('').addClass('hidden is-hidden').hide();
  }
}

function open_edit_post(post_id) {
  const cached = window.postsCache ? window.postsCache[post_id] : null;
  const existingImages = (cached && Array.isArray(cached.images)) ? cached.images : [];
  _clear_edit_image_previews(post_id);
  _set_edit_feedback(post_id, '');
  if (cached && typeof cached.comment === 'string') {
    $(`#edit-textarea-${post_id}`).val(cached.comment);
  }
  window.editPostImageState[post_id] = {
    kept: existingImages.map(img => ({ ...img })),
    newItems: []
  };
  render_edit_images_preview(post_id);

  $(`#post-text-${post_id}`).addClass('hidden is-hidden').hide();
  $(`#edit-box-${post_id}`).removeClass('hidden is-hidden').show();
  $(`#edit-textarea-${post_id}`).focus();
}

function cancel_edit_post(post_id) {
  _clear_edit_image_previews(post_id);
  _set_edit_feedback(post_id, '');
  const cached = window.postsCache ? window.postsCache[post_id] : null;
  $(`#edit-box-${post_id}`).addClass('hidden is-hidden').hide();
  if (cached && cached.comment) {
    $(`#post-text-${post_id}`).removeClass('hidden is-hidden').show();
  } else if ($(`#post-text-${post_id}`).text().trim()) {
    $(`#post-text-${post_id}`).removeClass('hidden is-hidden').show();
  }
}

function submit_edit_post(post_id) {
  let newContent = ($(`#edit-textarea-${post_id}`).val() || '').trim();
  const state = window.editPostImageState[post_id];
  const imgCount = state ? (state.kept.length + state.newItems.length) : 0;

  _set_edit_feedback(post_id, '');

  if (!newContent && imgCount === 0) {
    _set_edit_feedback(post_id, 'Isi postingan atau minimal satu gambar wajib ada.');
    return;
  }
  if (newContent.length > 5000) {
    _set_edit_feedback(post_id, 'Isi postingan melebihi batas 5000 karakter.');
    return;
  }

  let $btn = $(`#edit-box-${post_id} button.btn-save-edit`);
  $btn.prop('disabled', true).text('Menyimpan...');

  let ajaxOpts;
  if (state) {
    const fd = new FormData();
    fd.append('post_id_give', post_id);
    fd.append('comment_give', newContent);
    fd.append('keep_images', JSON.stringify(state.kept.map(img => img.filename)));
    state.newItems.forEach(item => fd.append('images', item.file));
    ajaxOpts = {
      type: 'POST',
      url: `/api/posts/${encodeURIComponent(post_id)}/edit`,
      data: fd,
      contentType: false,
      processData: false
    };
  } else {
    ajaxOpts = {
      type: 'POST',
      url: `/api/posts/${encodeURIComponent(post_id)}/edit`,
      data: {
        post_id_give: post_id,
        comment_give: newContent
      }
    };
  }

  $.ajax({
    ...ajaxOpts,
    success: function (res) {
      if (res.result === 'success') {
        if (res.changed === false) {
          cancel_edit_post(post_id);
          show_post_toast('Tidak ada perubahan pada postingan.', false);
          return;
        }
        const updatedComment = res.comment !== undefined ? res.comment : newContent;
        const updatedImages = Array.isArray(res.images) ? res.images : [];
        const isEditedNow = Boolean(res.is_edited);
        const editedAtNow = res.edited_at || res.updated_at || new Date().toISOString();
        if (window.postsCache && window.postsCache[post_id]) {
          window.postsCache[post_id].comment = updatedComment;
          window.postsCache[post_id].hashtags = Array.isArray(res.hashtags) ? res.hashtags : window.postsCache[post_id].hashtags;
          window.postsCache[post_id].images = updatedImages;
          window.postsCache[post_id].is_edited = isEditedNow;
          window.postsCache[post_id].edited_at = editedAtNow;
          window.postsCache[post_id].edit_count = res.edit_count || ((window.postsCache[post_id].edit_count || 0) + 1);
        }
        const renderedText = linkify_hashtags(escapeHtml(updatedComment));
        const $textEl = $(`#post-text-${post_id}`);
        $textEl.html(renderedText);
        if (updatedComment) {
          $textEl.removeClass('hidden is-hidden').show();
        } else {
          $textEl.addClass('hidden is-hidden').hide();
        }
        $(`#post-media-${post_id}`).html(render_post_images_html(updatedImages, post_id, false));
        _clear_edit_image_previews(post_id);
        _set_edit_feedback(post_id, '');
        $(`#edit-box-${post_id}`).addClass('hidden is-hidden').hide();

        const $badge = $(`#edited-badge-${post_id}`);
        if ($badge.length && isEditedNow) {
          const tsFormatted = format_edited_timestamp(editedAtNow);
          const badgeText = tsFormatted ? `· Edited (${tsFormatted})` : '· Edited';
          $badge
            .text(badgeText)
            .attr('title', tsFormatted ? `Diedit pada ${tsFormatted}` : 'Postingan telah diedit')
            .removeClass('hidden is-hidden')
            .show();
        }
        $(`#history-btn-${post_id}`).removeClass('hidden is-hidden').show();
        show_post_toast('Postingan berhasil diperbarui.', false);
      } else {
        _set_edit_feedback(post_id, res.msg || 'Gagal memperbarui postingan.');
      }
    },
    error: function (xhr) {
      if (xhr.status === 401) {
        handle_ajax_error(xhr, 'Sesi Anda telah berakhir.');
        return;
      }
      let errMsg = 'Gagal memperbarui postingan.';
      if (xhr.responseJSON && xhr.responseJSON.msg) {
        errMsg = xhr.responseJSON.msg;
      }
      _set_edit_feedback(post_id, errMsg);
    },
    complete: function () {
      $btn.prop('disabled', false).text('Simpan');
    }
  });
}

function _ensure_edit_history_modal() {
  if ($('#edit-history-modal').length) return;
  const modalHtml = `
    <div id="edit-history-modal" class="hidden fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/50 backdrop-blur-sm" style="display:none; position:fixed; inset:0; z-index:9999; background:rgba(0,0,0,0.48); align-items:center; justify-content:center; padding:1rem;">
      <div class="bg-surface-container-lowest rounded-2xl w-full max-w-xl shadow-xl border border-outline-variant/40 overflow-hidden flex flex-col max-h-[85vh]" style="background:#ffffff; border-radius:1rem; width:100%; max-width:36rem; max-height:85vh; display:flex; flex-direction:column; overflow:hidden; box-shadow:0 20px 50px rgba(0,0,0,0.2);">
        <div class="flex items-center justify-between px-5 py-3.5 border-b border-surface-container-high" style="display:flex; align-items:center; justify-content:space-between; padding:0.9rem 1.25rem; border-bottom:1px solid #efeeec;">
          <div style="display:flex; align-items:center; gap:0.5rem;">
            <span class="material-symbols-outlined text-[20px] text-primary" style="color:#583030;">history</span>
            <h3 class="font-headline-sm text-[17px] font-bold text-on-surface m-0" style="margin:0; font-size:1.05rem; font-weight:700; color:#1a1c1b;">Riwayat Edit Postingan</h3>
          </div>
          <button type="button" onclick="close_edit_history_modal()" class="p-1 rounded-full text-on-surface-variant hover:bg-surface-container-high border-0 bg-transparent cursor-pointer" style="border:0; background:transparent; cursor:pointer; padding:0.25rem;" aria-label="Tutup">&times;</button>
        </div>
        <div id="edit-history-meta" class="px-5 py-2 text-xs text-on-surface-variant bg-surface-container-low/60 border-b border-surface-container-high hidden" style="padding:0.5rem 1.25rem; font-size:0.78rem; color:#514443; background:#f4f3f1; border-bottom:1px solid #efeeec;"></div>
        <div id="edit-history-body" class="p-5 overflow-y-auto flex-1 space-y-3" style="padding:1.1rem 1.25rem; overflow-y:auto; flex:1;">
          <div class="text-center py-6 text-on-surface-variant">Memuat riwayat edit…</div>
        </div>
        <div class="flex items-center justify-end px-5 py-3 border-t border-surface-container-high bg-surface-container-low/40" style="display:flex; justify-content:flex-end; padding:0.75rem 1.25rem; border-top:1px solid #efeeec; background:#faf9f7;">
          <button type="button" onclick="close_edit_history_modal()" class="px-4 py-1.5 rounded-full bg-surface-container-high text-on-surface font-label-md text-label-md hover:bg-surface-container-highest border-0 cursor-pointer" style="border:0; border-radius:9999px; padding:0.4rem 1.1rem; background:#e9e8e6; color:#1a1c1b; cursor:pointer; font-weight:600;">Tutup</button>
        </div>
      </div>
    </div>
  `;
  $(document.body).append(modalHtml);
  $('#edit-history-modal').on('click', function (e) {
    if (e.target === this) close_edit_history_modal();
  });
}

function close_edit_history_modal() {
  $('#edit-history-modal').addClass('hidden').css('display', 'none');
}

function open_edit_history(post_id) {
  if (!post_id) return;
  _ensure_edit_history_modal();
  const $modal = $('#edit-history-modal');
  const $meta = $('#edit-history-meta');
  const $body = $('#edit-history-body');

  $meta.addClass('hidden').hide().text('');
  $body.html('<div class="text-center py-6 text-on-surface-variant" style="text-align:center; padding:1.5rem 0; color:#514443;"><i class="fa fa-spinner fa-spin mr-2"></i> Memuat riwayat edit…</div>');
  $modal.removeClass('hidden').css('display', 'flex');

  $.ajax({
    type: 'GET',
    url: `/api/posts/${encodeURIComponent(post_id)}/history`,
    success: function (res) {
      if (res.result !== 'success') {
        $body.html(`<div class="p-4 rounded-xl bg-error-container text-on-error-container text-sm">${escapeHtml(res.msg || 'Gagal memuat riwayat edit.')}</div>`);
        return;
      }
      const list = Array.isArray(res.history) ? res.history : [];
      const editedLabel = res.edited_at ? format_edited_timestamp(res.edited_at) : '';
      $meta
        .text(`Total edit: ${res.edit_count || list.length} · Menyimpan maksimal ${res.max_history || 20} revisi terbaru${editedLabel ? ' · Terakhir diedit: ' + editedLabel : ''}`)
        .removeClass('hidden')
        .show();

      if (list.length === 0) {
        $body.html('<div class="text-center py-6 text-on-surface-variant text-sm" style="text-align:center; color:#514443;">Belum ada riwayat perubahan untuk postingan ini.</div>');
        return;
      }

      const itemsHtml = list.map((rev) => {
        const tsText = escapeHtml(format_edited_timestamp(rev.edited_at) || rev.edited_at || '-');
        const verNum = Number(rev.version || 1);
        const summaryText = escapeHtml(rev.change_summary || 'Memperbarui postingan');
        const prevText = escapeHtml(rev.previous_content || '');
        const newText = escapeHtml(rev.new_content || '');
        const prevMediaCnt = Number(rev.previous_image_count || 0);
        const newMediaCnt = Number(rev.new_image_count || 0);
        const mediaNote = (prevMediaCnt !== newMediaCnt || Number(rev.added_image_count || 0) > 0 || Number(rev.removed_image_count || 0) > 0)
          ? `<div style="margin-top:0.45rem; font-size:0.75rem; color:#675c59;">Media: ${prevMediaCnt} &rarr; ${newMediaCnt} gambar (media terhapus tidak dipulihkan)</div>`
          : '';
        return `
          <div style="border:1px solid #e9e8e6; border-radius:0.75rem; padding:0.85rem; margin-bottom:0.75rem; background:#faf9f7;">
            <div style="display:flex; align-items:center; justify-content:space-between; gap:0.5rem; margin-bottom:0.4rem; flex-wrap:wrap;">
              <span style="font-size:0.75rem; font-weight:700; color:#583030; background:#ecdcd8; padding:0.15rem 0.55rem; border-radius:9999px;">Revisi #${verNum}</span>
              <span style="font-size:0.75rem; color:#675c59;">${tsText}</span>
            </div>
            <div style="font-size:0.78rem; font-weight:600; color:#514443; margin-bottom:0.5rem;">${summaryText}</div>
            <div style="background:#ffffff; border:1px solid #efeeec; border-radius:0.5rem; padding:0.55rem 0.7rem; margin-bottom:0.4rem;">
              <div style="font-size:0.7rem; font-weight:700; color:#837373; text-transform:uppercase; margin-bottom:0.2rem;">Sebelumnya</div>
              <div style="font-size:0.85rem; color:#514443; white-space:pre-wrap; word-break:break-word;">${prevText || '<em style="color:#837373;">(Tanpa teks)</em>'}</div>
            </div>
            <div style="background:#ffffff; border:1px solid #d5c2c1; border-radius:0.5rem; padding:0.55rem 0.7rem;">
              <div style="font-size:0.7rem; font-weight:700; color:#583030; text-transform:uppercase; margin-bottom:0.2rem;">Sesudah</div>
              <div style="font-size:0.85rem; color:#1a1c1b; white-space:pre-wrap; word-break:break-word;">${newText || '<em style="color:#837373;">(Tanpa teks)</em>'}</div>
            </div>
            ${mediaNote}
          </div>
        `;
      }).join('');

      $body.html(itemsHtml);
    },
    error: function (xhr) {
      let msg = 'Gagal memuat riwayat edit.';
      if (xhr.responseJSON && xhr.responseJSON.msg) {
        msg = xhr.responseJSON.msg;
      }
      $body.html(`<div style="padding:0.85rem; border-radius:0.75rem; background:#ffdad6; color:#93000a; font-size:0.85rem;">${escapeHtml(msg)}</div>`);
    }
  });
}

function delete_post(post_id) {
  if (!confirm('Apakah Anda yakin ingin menghapus postingan ini? Tindakan ini tidak dapat dibatalkan.')) {
    return;
  }

  $.ajax({
    type: 'POST',
    url: `/api/posts/${encodeURIComponent(post_id)}/delete`,
    data: {
      post_id_give: post_id
    },
    success: function (res) {
      if (res.result === 'success') {
        $(`#${post_id}`).fadeOut(300, function () {
          $(this).remove();
          let remaining = $('#post-box > article, #post-box > .box').length;
          if (remaining === 0) {
            if (window.location.pathname.startsWith('/bookmarks')) {
              render_empty_bookmarks();
            } else {
              get_posts();
            }
          }
        });
      } else {
        alert(res.msg || 'Gagal menghapus postingan.');
      }
    },
    error: function (xhr) {
      handle_ajax_error(xhr, 'Gagal menghapus postingan.');
    }
  });
}

// ==========================================
// NOTIFICATION SYSTEM (SWEETER V2)
// ==========================================

function update_notification_badges(count) {
  let num = parseInt(count || '0', 10);
  let display = num > 99 ? '99+' : num.toString();

  let $navBadge = $('#nav-unread-badge');
  let $headerBadge = $('#header-unread-badge');
  let $pageBadge = $('#page-unread-count');

  if (num > 0) {
    if ($navBadge.length) {
      $navBadge.text(display).removeClass('hidden');
    }
    if ($headerBadge.length) {
      $headerBadge.text(display).removeClass('hidden');
    }
    if ($pageBadge.length) {
      $pageBadge.text(num).removeClass('hidden');
    }
  } else {
    if ($navBadge.length) {
      $navBadge.addClass('hidden');
    }
    if ($headerBadge.length) {
      $headerBadge.addClass('hidden');
    }
    if ($pageBadge.length) {
      $pageBadge.text('0');
    }
  }
}

function fetch_unread_notification_count() {
  $.ajax({
    type: 'GET',
    url: '/api/notifications/unread_count',
    success: function (res) {
      if (res.result === 'success') {
        update_notification_badges(res.unread_count);
      }
    }
  });
}

function render_empty_notifications() {
  $('#notifications-box').html(`
    <div class="text-center py-16 px-6 bg-surface-container-lowest rounded-xl shadow-sm my-2" id="notifications-empty-state">
      <span class="material-symbols-outlined text-[48px] text-outline-variant mb-2 block mx-auto">notifications_off</span>
      <h3 class="font-headline-sm text-[18px] font-bold text-on-surface mb-1">Belum ada notifikasi</h3>
      <p class="font-body-sm text-secondary max-w-sm mx-auto mb-4 leading-relaxed">
        Saat seseorang mengikuti Anda, bereaksi, atau mengomentari kiriman Anda, pemberitahuan akan muncul di sini.
      </p>
      <a href="/" class="inline-block px-5 py-2 rounded-full bg-primary-container text-on-primary font-label-md text-label-md hover:bg-primary transition-all border-0 cursor-pointer shadow-sm no-underline">
        Kembali ke Timeline
      </a>
    </div>
  `);
}

function render_notification_item(notif) {
  let actor = notif.actor_info || {};
  let actorName = escapeHtml(actor.profile_name || notif.actor);
  let actorUsername = escapeHtml(notif.actor);
  let avatarUrl = sanitizeAvatarUrl(actor.profile_pic_real || 'profile_pics/profile_placeholder.png');
  let timeStr = time2str(new Date(notif.created_at));
  let isRead = Boolean(notif.is_read);

  // Icon & styling per tipe notifikasi
  let typeIcon = 'notifications';
  let typeBg = 'bg-primary-container text-on-primary';
  let targetUrl = '/';

  if (notif.type === 'follow') {
    typeIcon = 'person_add';
    typeBg = 'bg-primary-container text-on-primary';
    targetUrl = `/user/${encodeURIComponent(notif.actor)}`;
  } else if (notif.type === 'reaction') {
    if (notif.action_type === 'stars') {
      typeIcon = 'star';
      typeBg = 'bg-[#e69138] text-white';
    } else if (notif.action_type === 'thumbs') {
      typeIcon = 'thumb_up';
      typeBg = 'bg-[#3d85c6] text-white';
    } else {
      typeIcon = 'favorite';
      typeBg = 'bg-error text-white';
    }
    targetUrl = notif.post_exists && notif.post_id ? `/#${encodeURIComponent(notif.post_id)}` : 'javascript:void(0)';
  } else if (notif.type === 'comment') {
    typeIcon = 'chat_bubble';
    typeBg = 'bg-secondary text-white';
    targetUrl = notif.post_exists && notif.post_id ? `/#${encodeURIComponent(notif.post_id)}` : 'javascript:void(0)';
  } else if (notif.type === 'reply') {
    typeIcon = 'reply';
    typeBg = 'bg-tertiary-container text-on-tertiary-container';
    targetUrl = notif.post_exists && notif.post_id ? `/#${encodeURIComponent(notif.post_id)}` : 'javascript:void(0)';
  } else if (notif.type === 'comment_reaction') {
    typeIcon = 'add_reaction';
    typeBg = 'bg-primary-container text-on-primary';
    targetUrl = notif.post_exists && notif.post_id ? `/post/${encodeURIComponent(notif.post_id)}` : 'javascript:void(0)';
  } else if (notif.type === 'repost') {
    typeIcon = 'repeat';
    typeBg = 'bg-primary-container text-on-primary';
    targetUrl = notif.post_exists && notif.post_id ? `/#${encodeURIComponent(notif.post_id)}` : 'javascript:void(0)';
  } else if (notif.type === 'quote') {
    typeIcon = 'format_quote';
    typeBg = 'bg-primary-container text-on-primary';
    targetUrl = notif.post_exists && notif.post_id ? `/#${encodeURIComponent(notif.post_id)}` : 'javascript:void(0)';
  } else if (notif.type === 'direct_message') {
    typeIcon = 'mail';
    typeBg = 'bg-primary-container text-on-primary';
    targetUrl = notif.conversation_id ? `/messages?conversation_id=${encodeURIComponent(notif.conversation_id)}` : '/messages';
  } else if (notif.type === 'poll_vote') {
    typeIcon = 'how_to_vote';
    typeBg = 'bg-primary-container text-on-primary';
    targetUrl = notif.post_exists && notif.post_id ? `/post/${encodeURIComponent(notif.post_id)}` : 'javascript:void(0)';
  } else if (notif.type === 'poll_closed') {
    typeIcon = 'poll';
    typeBg = 'bg-secondary text-white';
    targetUrl = notif.post_exists && notif.post_id ? `/post/${encodeURIComponent(notif.post_id)}` : 'javascript:void(0)';
  }

  let postSnippetHtml = '';
  if (notif.post_snippet) {
    postSnippetHtml = `
      <div class="mt-1.5 p-2 rounded-lg bg-surface-container-low text-on-surface-variant font-caption text-caption line-clamp-2 italic border-l-2 border-outline-variant">
        "${escapeHtml(notif.post_snippet)}"
      </div>
    `;
  } else if (notif.post_id && !notif.post_exists) {
    postSnippetHtml = `
      <div class="mt-1 text-on-surface-variant font-caption text-caption italic opacity-75">
        (Postingan ini telah dihapus)
      </div>
    `;
  }

  let cardBg = isRead
    ? 'bg-surface-container-lowest hover:bg-surface-container-low'
    : 'bg-surface-container-high/60 border-l-4 border-primary hover:bg-surface-container-high';

  let unreadIndicator = isRead
    ? ''
    : `<span class="w-2.5 h-2.5 rounded-full bg-primary shrink-0" id="unread-dot-${notif._id}"></span>`;

  let markReadBtn = isRead
    ? ''
    : `
      <button type="button"
              onclick="mark_single_notification_read('${notif._id}', event)"
              class="p-1.5 rounded-full hover:bg-surface-container text-on-surface-variant hover:text-primary transition-colors border-0 bg-transparent cursor-pointer shrink-0"
              title="Tandai telah dibaca"
              id="mark-read-btn-${notif._id}">
        <span class="material-symbols-outlined text-[20px]">check_circle</span>
      </button>
    `;

  return `
    <article class="p-space-md rounded-xl transition-all shadow-sm cursor-pointer mb-space-sm flex items-start gap-space-md ${cardBg}"
             id="notif-card-${notif._id}"
             onclick="handle_notification_click('${notif._id}', '${targetUrl}', ${isRead})">
      <!-- Actor Avatar with mini type badge -->
      <div class="relative shrink-0">
        <a href="/user/${encodeURIComponent(notif.actor)}" onclick="event.stopPropagation();">
          <img class="w-11 h-11 rounded-full object-cover shrink-0" src="${avatarUrl}" alt="${actorName}" onerror="this.src='/static/profile_pics/profile_placeholder.png'"/>
        </a>
        <span class="absolute -bottom-1 -right-1 w-5 h-5 rounded-full flex items-center justify-center text-[12px] shadow-sm ${typeBg}">
          <span class="material-symbols-outlined text-[12px] leading-none">${typeIcon}</span>
        </span>
      </div>

      <!-- Notification Content -->
      <div class="flex-1 min-w-0">
        <div class="flex items-baseline gap-1.5 flex-wrap">
          <a href="/user/${encodeURIComponent(notif.actor)}" onclick="event.stopPropagation();" class="font-label-md text-label-md text-on-surface font-semibold hover:underline no-underline">
            ${actorName}
          </a>
          <span class="font-body-sm text-body-sm text-on-surface-variant">
            ${escapeHtml(notif.message)}
          </span>
        </div>

        ${postSnippetHtml}

        <div class="flex items-center gap-2 mt-1.5 text-on-surface-variant font-caption text-caption">
          <span>${timeStr}</span>
        </div>
      </div>

      <!-- Read state & Action -->
      <div class="flex items-center gap-space-xs shrink-0 self-center">
        ${unreadIndicator}
        ${markReadBtn}
      </div>
    </article>
  `;
}

function load_notifications(cursor, append = false) {
  if (window.notifsLoading) return;
  window.notifsLoading = true;

  if (append) {
    $('#notif-loading').removeClass('hidden');
    $('#notif-load-more-btn').prop('disabled', true).html('<i class="fa fa-spinner fa-spin mr-1"></i> Memuat...');
  } else {
    $('#notif-load-more-container').addClass('hidden');
    $('#notifications-box').html(`
      <div class="text-center text-on-surface-variant py-10 font-body-sm">
        <i class="fa fa-spinner fa-spin text-xl text-primary mr-2"></i> Memuat notifikasi…
      </div>
    `);
  }

  let requestUrl = '/api/notifications?limit=20';
  if (cursor) {
    requestUrl += `&cursor=${encodeURIComponent(cursor)}`;
  }

  $.ajax({
    type: 'GET',
    url: requestUrl,
    success: function (res) {
      if (res.result === 'success') {
        let notifs = res.notifications || [];
        window.notifsNextCursor = res.next_cursor;
        window.notifsHasMore = Boolean(res.has_more);

        update_notification_badges(res.unread_count);

        if (!append) {
          $('#notifications-box').empty();
        }

        if (!notifs || notifs.length === 0) {
          if (!append) {
            render_empty_notifications();
          }
          $('#notif-load-more-container').addClass('hidden');
          return;
        }

        for (let i = 0; i < notifs.length; i++) {
          $('#notifications-box').append(render_notification_item(notifs[i]));
        }

        if (window.notifsHasMore) {
          $('#notif-load-more-container').removeClass('hidden');
          $('#notif-load-more-btn').prop('disabled', false).html('Load More');
        } else {
          $('#notif-load-more-container').addClass('hidden');
        }
      } else {
        handle_ajax_error(null, res.msg || 'Gagal memuat notifikasi.');
      }
    },
    error: function (xhr) {
      handle_ajax_error(xhr, 'Gagal memuat notifikasi.');
    },
    complete: function () {
      window.notifsLoading = false;
      $('#notif-loading').addClass('hidden');
    }
  });
}

function handle_notification_click(notificationId, targetUrl, isRead) {
  if (isRead) {
    if (targetUrl && targetUrl !== 'javascript:void(0)') {
      window.location.href = targetUrl;
    }
    return;
  }

  // Tandai sebagai dibaca sebelum navigasi
  $.ajax({
    type: 'POST',
    url: `/api/notifications/${encodeURIComponent(notificationId)}/read`,
    success: function (res) {
      if (res.result === 'success') {
        update_notification_badges(res.unread_count);
        let $card = $(`#notif-card-${notificationId}`);
        $card.removeClass('bg-surface-container-high/60 border-l-4 border-primary')
          .addClass('bg-surface-container-lowest');
        $(`#unread-dot-${notificationId}`).remove();
        $(`#mark-read-btn-${notificationId}`).remove();
      }
    },
    complete: function () {
      if (targetUrl && targetUrl !== 'javascript:void(0)') {
        window.location.href = targetUrl;
      }
    }
  });
}

function mark_single_notification_read(notificationId, event) {
  if (event) {
    event.stopPropagation();
  }

  let $btn = $(`#mark-read-btn-${notificationId}`);
  $btn.prop('disabled', true);

  $.ajax({
    type: 'POST',
    url: `/api/notifications/${encodeURIComponent(notificationId)}/read`,
    success: function (res) {
      if (res.result === 'success') {
        update_notification_badges(res.unread_count);
        let $card = $(`#notif-card-${notificationId}`);
        $card.removeClass('bg-surface-container-high/60 border-l-4 border-primary')
          .addClass('bg-surface-container-lowest');
        $(`#unread-dot-${notificationId}`).fadeOut(200, function () { $(this).remove(); });
        $btn.fadeOut(200, function () { $(this).remove(); });
      } else {
        alert(res.msg || 'Gagal menandai notifikasi dibaca.');
      }
    },
    error: function (xhr) {
      handle_ajax_error(xhr, 'Gagal menandai notifikasi dibaca.');
    }
  });
}

function mark_all_notifications_read() {
  let $btn = $('#mark-all-read-btn');
  $btn.prop('disabled', true).addClass('opacity-75');

  $.ajax({
    type: 'POST',
    url: '/api/notifications/read_all',
    success: function (res) {
      if (res.result === 'success') {
        update_notification_badges(0);
        // Ubah tampilan semua kartu notifikasi menjadi sudah dibaca
        $('#notifications-box > article').each(function () {
          $(this).removeClass('bg-surface-container-high/60 border-l-4 border-primary')
            .addClass('bg-surface-container-lowest');
        });
        $('[id^="unread-dot-"]').remove();
        $('[id^="mark-read-btn-"]').remove();
      } else {
        alert(res.msg || 'Gagal menandai semua notifikasi dibaca.');
      }
    },
    error: function (xhr) {
      handle_ajax_error(xhr, 'Gagal menandai semua notifikasi dibaca.');
    },
    complete: function () {
      $btn.prop('disabled', false).removeClass('opacity-75');
    }
  });
}

// Global auto-fetch badge jika ada elemen badge pada halaman
$(document).ready(function () {
  if ($('#nav-unread-badge').length || $('#header-unread-badge').length) {
    fetch_unread_notification_count();
  }
});

// --- Repost & Quote Post Client Functions ---

function hide_all_repost_dropdowns() {
  $('[id^="repost-dropdown-"]').addClass('hidden is-hidden');
}

function toggle_repost_dropdown(postId, event) {
  if (event) {
    event.stopPropagation();
  }
  let $dd = $(`#repost-dropdown-${postId}`);
  let isCurrentlyHidden = $dd.hasClass('hidden') || $dd.hasClass('is-hidden');
  hide_all_repost_dropdowns();
  if (isCurrentlyHidden) {
    $dd.removeClass('hidden is-hidden');
  }
}

$(document).on('click', function (e) {
  if (!$(e.target).closest('.repost-menu-container').length) {
    hide_all_repost_dropdowns();
  }
});

function toggle_repost(postId) {
  let p = window.postsCache ? window.postsCache[postId] : null;
  let isCurrentlyReposted = p ? Boolean(p.repost_by_me) : false;
  let endpoint = isCurrentlyReposted
    ? `/api/posts/${encodeURIComponent(postId)}/unrepost`
    : `/api/posts/${encodeURIComponent(postId)}/repost`;

  $.ajax({
    type: 'POST',
    url: endpoint,
    success: function (res) {
      if (res.result === 'success') {
        let isReposted = Boolean(res.is_reposted);
        let newCount = res.count_repost !== undefined ? res.count_repost : 0;
        if (p) {
          p.repost_by_me = isReposted;
          p.count_repost = newCount;
        }

        // Update UI counters and icons across both Stitch and Bulma
        let $icon = $(`#repost-icon-${postId}`);
        let $btn = $icon.closest('.btn-repost');
        let $num = $(`#repost-num-${postId}`);

        let $iconBulma = $(`#repost-icon-bulma-${postId}`);
        let $btnBulma = $iconBulma.closest('.btn-repost');
        let $numBulma = $(`#repost-num-bulma-${postId}`);

        if (isReposted) {
          $icon.addClass('text-primary');
          $btn.addClass('text-primary font-bold');
          $iconBulma.addClass('has-text-primary');
          $btnBulma.addClass('has-text-primary has-text-weight-bold');
        } else {
          $icon.removeClass('text-primary');
          $btn.removeClass('text-primary font-bold');
          $iconBulma.removeClass('has-text-primary');
          $btnBulma.removeClass('has-text-primary has-text-weight-bold');
        }

        $num.text(num2str(newCount));
        $numBulma.text(num2str(newCount));

        // If on user profile feed, refresh feed so repost appear or disappear
        if (window.currentProfileUsername) {
          get_posts(window.currentProfileUsername, window.currentFeedTab || 'following', '', false);
        }
      } else {
        alert(res.msg || 'Operasi repost gagal.');
      }
    },
    error: function (xhr) {
      handle_ajax_error(xhr, 'Operasi repost gagal.');
    }
  });
}

function open_quote_modal(postId) {
  let p = window.postsCache ? window.postsCache[postId] : null;
  $('#quote-target-id').val(postId);
  $('#quote-textarea').val('');

  if (p) {
    $('#quote-preview-avatar').attr('src', sanitizeAvatarUrl(p.profile_pic_real));
    $('#quote-preview-name').text(p.profile_name || p.username);
    $('#quote-preview-username').text(`@${p.username}`);
    $('#quote-preview-comment').text(p.comment || (p.images && p.images.length ? `[${p.images.length} Gambar]` : ''));
    $('#quote-preview-card').removeClass('hidden is-hidden');
  } else {
    $('#quote-preview-card').addClass('hidden is-hidden');
  }

  $('#quote-modal').removeClass('hidden is-hidden').addClass('is-active flex');
  setTimeout(function () {
    $('#quote-textarea').focus();
  }, 100);
}

function close_quote_modal() {
  $('#quote-modal').addClass('hidden is-hidden').removeClass('is-active flex');
  $('#quote-target-id').val('');
  $('#quote-textarea').val('');
}

function submit_quote_post() {
  let targetId = $('#quote-target-id').val();
  let comment = $('#quote-textarea').val().trim();

  if (!comment) {
    alert('Komentar kutipan tidak boleh kosong.');
    return;
  }

  if (comment.length > 5000) {
    alert('Komentar kutipan melebihi batas maksimal 5000 karakter.');
    return;
  }

  let $btn = $('#btn-submit-quote');
  $btn.prop('disabled', true).addClass('opacity-75');

  $.ajax({
    type: 'POST',
    url: `/api/posts/${encodeURIComponent(targetId)}/quote`,
    contentType: 'application/json',
    data: JSON.stringify({ comment: comment }),
    success: function (res) {
      if (res.result === 'success') {
        close_quote_modal();
        // Refresh feed
        if (typeof get_posts === 'function') {
          get_posts(window.currentProfileUsername || '', window.currentFeedTab || 'following', '', false);
        } else if (typeof load_bookmarks === 'function' && window.isBookmarksPage) {
          load_bookmarks('', false);
        }
      } else {
        alert(res.msg || 'Gagal mengirim kutipan.');
      }
    },
    error: function (xhr) {
      handle_ajax_error(xhr, 'Gagal mengirim kutipan.');
    },
    complete: function () {
      $btn.prop('disabled', false).removeClass('opacity-75');
    }
  });
}

$(document).on('keydown', function (e) {
  if (e.key === 'Escape' && !$('#quote-modal').hasClass('hidden')) {
    close_quote_modal();
  }
});

// --- Explore & Trending & Search Client Functions ---

window.currentExploreTab = 'trending';
window.currentTrendingPeriod = 'week';
window.currentTopicTag = '';
window.currentTopicSort = 'trending';

function init_explore_page() {
  const urlParams = new URLSearchParams(window.location.search);
  const qParam = urlParams.get('q');
  const tabParam = urlParams.get('tab');

  // Live search input with 300ms debounce
  let searchTimer = null;
  $('#explore-search-input').on('input', function () {
    let q = $(this).val().trim();
    if (q) {
      $('#clear-search-btn').removeClass('hidden');
    } else {
      $('#clear-search-btn').addClass('hidden');
    }
    clearTimeout(searchTimer);
    searchTimer = setTimeout(function () {
      execute_explore_search(q);
    }, 300);
  });

  $('#explore-search-input').on('keydown', function (e) {
    if (e.key === 'Enter') {
      clearTimeout(searchTimer);
      execute_explore_search($(this).val().trim());
    }
  });

  $('#clear-search-btn').on('click', function () {
    $('#explore-search-input').val('');
    $(this).addClass('hidden');
    execute_explore_search('');
  });

  if (qParam) {
    $('#explore-search-input').val(qParam);
    $('#clear-search-btn').removeClass('hidden');
    execute_explore_search(qParam);
  } else if (tabParam) {
    switch_explore_tab(tabParam);
  } else {
    switch_explore_tab('trending');
  }
}

function switch_explore_tab(tab) {
  if (['trending', 'topics', 'people', 'latest'].indexOf(tab) === -1) {
    tab = 'trending';
  }
  window.currentExploreTab = tab;

  // Update tabs visual state
  $('.explore-tab').removeClass('text-primary font-bold').addClass('text-on-surface-variant font-medium');
  $('.explore-tab .tab-indicator').addClass('hidden');

  let $activeBtn = $(`#tab-${tab}`);
  $activeBtn.removeClass('text-on-surface-variant font-medium').addClass('text-primary font-bold');
  $activeBtn.find('.tab-indicator').removeClass('hidden');

  // Hide search results when switching tabs
  $('#search-results-section').addClass('hidden');

  if (tab === 'trending') {
    $('#period-chips-container').removeClass('hidden');
    $('#explore-post-box').removeClass('hidden');
    $('#explore-topics-box').addClass('hidden');
    $('#explore-people-box').addClass('hidden');
    load_trending_posts(window.currentTrendingPeriod || 'week');
  } else if (tab === 'topics') {
    $('#period-chips-container').addClass('hidden');
    $('#explore-post-box').addClass('hidden');
    $('#explore-topics-box').removeClass('hidden');
    $('#explore-people-box').addClass('hidden');
    load_explore_topics();
  } else if (tab === 'people') {
    $('#period-chips-container').addClass('hidden');
    $('#explore-post-box').addClass('hidden');
    $('#explore-topics-box').addClass('hidden');
    $('#explore-people-box').removeClass('hidden');
    load_discover_people();
  } else if (tab === 'latest') {
    $('#period-chips-container').addClass('hidden');
    $('#explore-post-box').removeClass('hidden');
    $('#explore-topics-box').addClass('hidden');
    $('#explore-people-box').addClass('hidden');
    load_latest_explore_posts();
  }
}

function switch_trending_period(period) {
  if (['today', 'week', 'all'].indexOf(period) === -1) {
    period = 'week';
  }
  window.currentTrendingPeriod = period;

  // Update period chip styles
  $('.trending-chip').removeClass('bg-primary-container text-on-primary shadow-sm')
    .addClass('bg-surface-container-high text-on-surface-variant hover:text-on-surface');

  $(`.trending-chip[data-period="${period}"]`)
    .removeClass('bg-surface-container-high text-on-surface-variant hover:text-on-surface')
    .addClass('bg-primary-container text-on-primary shadow-sm');

  load_trending_posts(period);
}

function load_trending_posts(period) {
  $('#explore-post-box').html(`
    <div class="text-center text-on-surface-variant py-8 font-body-sm">
      <i class="fa fa-spinner fa-spin text-xl text-primary mr-2"></i> Memuat postingan trending…
    </div>
  `);

  $.ajax({
    type: 'GET',
    url: `/api/trending?period=${encodeURIComponent(period)}&limit=25`,
    success: function (res) {
      if (res.result === 'success') {
        let posts = res.posts || [];
        $('#explore-post-box').empty();
        if (posts.length === 0) {
          let periodLabel = period === 'today' ? 'hari ini' : (period === 'week' ? 'minggu ini' : 'semua waktu');
          $('#explore-post-box').html(`
            <div class="text-center py-12 px-6 bg-surface-container-lowest rounded-xl shadow-sm my-2">
              <span class="material-symbols-outlined text-[44px] text-outline-variant mb-2 block mx-auto">trending_up</span>
              <h3 class="font-headline-sm text-[17px] font-bold text-on-surface mb-1">Belum ada postingan trending</h3>
              <p class="font-body-sm text-secondary max-w-sm mx-auto mb-4 leading-relaxed">
                Belum ada postingan yang trending untuk periode ${periodLabel}. Mulai obrolan seru dan buat postingan Anda viral!
              </p>
            </div>
          `);
          return;
        }

        for (let i = 0; i < posts.length; i++) {
          $('#explore-post-box').append(render_post_card(posts[i], true));
        }
      } else {
        $('#explore-post-box').html(`
          <div class="text-center py-8 text-on-surface-variant font-body-sm">
            <p>${escapeHtml(res.msg || 'Gagal memuat postingan trending.')}</p>
          </div>
        `);
      }
    },
    error: function (xhr) {
      handle_ajax_error(xhr, 'Gagal memuat postingan trending.');
    }
  });
}

function load_explore_topics() {
  $('#explore-topics-box').html(`
    <div class="text-center text-on-surface-variant py-8 font-body-sm">
      <i class="fa fa-spinner fa-spin text-xl text-primary mr-2"></i> Memuat topik populer…
    </div>
  `);

  $.ajax({
    type: 'GET',
    url: '/api/trending/hashtags?limit=30',
    success: function (res) {
      if (res.result === 'success') {
        let tags = res.hashtags || [];
        $('#explore-topics-box').empty();
        if (tags.length === 0) {
          $('#explore-topics-box').html(`
            <div class="text-center py-12 px-6 bg-surface-container-lowest rounded-xl shadow-sm my-2">
              <span class="material-symbols-outlined text-[44px] text-outline-variant mb-2 block mx-auto">tag</span>
              <h3 class="font-headline-sm text-[17px] font-bold text-on-surface mb-1">Belum ada topik</h3>
              <p class="font-body-sm text-secondary max-w-sm mx-auto mb-4 leading-relaxed">
                Gunakan hashtag (misal: #teknologi, #sweeter) pada postingan Anda untuk memicu topik baru!
              </p>
            </div>
          `);
          return;
        }

        let html = '<div class="grid grid-cols-1 gap-2.5">';
        for (let i = 0; i < tags.length; i++) {
          let t = tags[i];
          html += `
            <a href="${t.url}" class="group p-4 bg-surface-container-lowest rounded-xl shadow-sm hover:shadow-md transition-all flex items-center justify-between no-underline text-inherit cursor-pointer">
              <div class="flex items-center gap-3">
                <div class="w-10 h-10 rounded-full bg-secondary-container/60 flex items-center justify-center text-primary shrink-0">
                  <span class="material-symbols-outlined text-[20px]">tag</span>
                </div>
                <div>
                  <span class="font-label-md text-label-md text-primary font-bold group-hover:underline">${escapeHtml(t.display_tag)}</span>
                  <p class="font-caption text-caption text-on-surface-variant m-0">${t.post_count} postingan relevan</p>
                </div>
              </div>
              <span class="material-symbols-outlined text-outline text-[20px] group-hover:translate-x-0.5 transition-transform">arrow_forward</span>
            </a>
          `;
        }
        html += '</div>';
        $('#explore-topics-box').html(html);
      }
    },
    error: function (xhr) {
      handle_ajax_error(xhr, 'Gagal memuat topik populer.');
    }
  });
}

function load_discover_people() {
  $('#explore-people-box').html(`
    <div class="text-center text-on-surface-variant py-8 font-body-sm">
      <i class="fa fa-spinner fa-spin text-xl text-primary mr-2"></i> Mencari rekomendasi pengguna…
    </div>
  `);

  $.ajax({
    type: 'GET',
    url: '/api/discover/people?limit=15',
    success: function (res) {
      if (res.result === 'success') {
        let users = res.users || [];
        $('#explore-people-box').empty();
        if (users.length === 0) {
          $('#explore-people-box').html(`
            <div class="text-center py-12 px-6 bg-surface-container-lowest rounded-xl shadow-sm my-2">
              <span class="material-symbols-outlined text-[44px] text-outline-variant mb-2 block mx-auto">group_add</span>
              <h3 class="font-headline-sm text-[17px] font-bold text-on-surface mb-1">Semua sudah terhubung!</h3>
              <p class="font-body-sm text-secondary max-w-sm mx-auto mb-4 leading-relaxed">
                Anda sudah mengikuti semua pengguna aktif yang tersedia di Sweeter.
              </p>
            </div>
          `);
          return;
        }

        let html = '<div class="flex flex-col gap-2.5">';
        for (let i = 0; i < users.length; i++) {
          let u = users[i];
          let avatarUrl = sanitizeAvatarUrl(u.profile_pic_real);
          let reasonBadge = u.recommendation_reason
            ? `<span class="inline-flex items-center gap-1 text-[11px] font-semibold text-primary bg-secondary-container/50 px-2 py-0.5 rounded-full mt-1"><span class="material-symbols-outlined text-[13px]">verified</span> ${escapeHtml(u.recommendation_reason)}</span>`
            : '';

          html += `
            <div class="p-4 bg-surface-container-lowest rounded-xl shadow-sm hover:shadow-md transition-all flex items-center justify-between gap-3">
              <a href="/user/${encodeURIComponent(u.username)}" class="flex items-center gap-3 min-w-0 no-underline text-inherit group">
                <img src="${avatarUrl}" class="w-12 h-12 rounded-full object-cover shrink-0" onerror="this.src='/static/profile_pics/profile_placeholder.png'"/>
                <div class="flex flex-col min-w-0">
                  <div class="flex items-center gap-1.5 flex-wrap">
                    <span class="font-label-md text-label-md font-bold text-on-surface group-hover:underline truncate">${escapeHtml(u.profile_name)}</span>
                    <span class="font-caption text-caption text-on-surface-variant truncate">@${escapeHtml(u.username)}</span>
                  </div>
                  ${u.profile_info ? `<p class="font-body-sm text-body-sm text-on-surface-variant m-0 line-clamp-1">${escapeHtml(u.profile_info)}</p>` : ''}
                  <div class="flex items-center gap-2 mt-0.5">
                    <span class="font-caption text-caption text-on-surface-variant">${u.follower_count || 0} followers</span>
                    ${reasonBadge}
                  </div>
                </div>
              </a>
              <button type="button"
                      class="px-4 py-1.5 rounded-full bg-primary-container text-on-primary font-label-md text-label-md hover:bg-primary transition-all border-0 cursor-pointer shrink-0 shadow-sm"
                      data-username="${escapeHtml(u.username)}"
                      onclick="toggle_follow_simple('${escapeHtml(u.username)}', this)">
                Follow
              </button>
            </div>
          `;
        }
        html += '</div>';
        $('#explore-people-box').html(html);
      }
    },
    error: function (xhr) {
      handle_ajax_error(xhr, 'Gagal memuat rekomendasi pengguna.');
    }
  });
}

function load_latest_explore_posts() {
  $('#explore-post-box').html(`
    <div class="text-center text-on-surface-variant py-8 font-body-sm">
      <i class="fa fa-spinner fa-spin text-xl text-primary mr-2"></i> Memuat postingan terbaru…
    </div>
  `);

  $.ajax({
    type: 'GET',
    url: '/get_posts?tab=explore&limit=25',
    success: function (res) {
      if (res.result === 'success') {
        let posts = res.posts || [];
        $('#explore-post-box').empty();
        if (posts.length === 0) {
          $('#explore-post-box').html(`
            <div class="text-center py-12 px-6 bg-surface-container-lowest rounded-xl shadow-sm my-2">
              <span class="material-symbols-outlined text-[44px] text-outline-variant mb-2 block mx-auto">article</span>
              <h3 class="font-headline-sm text-[17px] font-bold text-on-surface mb-1">Belum ada postingan publik</h3>
              <p class="font-body-sm text-secondary max-w-sm mx-auto mb-4 leading-relaxed">
                Jadilah orang pertama yang membagikan pemikiran Anda di Sweeter!
              </p>
            </div>
          `);
          return;
        }

        for (let i = 0; i < posts.length; i++) {
          $('#explore-post-box').append(render_post_card(posts[i], true));
        }
      }
    },
    error: function (xhr) {
      handle_ajax_error(xhr, 'Gagal memuat postingan terbaru.');
    }
  });
}

function load_topic_posts(tag, sort) {
  if (!sort) sort = 'trending';
  window.currentTopicSort = sort;

  $('#topic-post-box').html(`
    <div class="text-center text-on-surface-variant py-8 font-body-sm">
      <i class="fa fa-spinner fa-spin text-xl text-primary mr-2"></i> Memuat postingan untuk #${escapeHtml(tag)}…
    </div>
  `);

  $.ajax({
    type: 'GET',
    url: `/api/tags/${encodeURIComponent(tag)}/posts?sort=${encodeURIComponent(sort)}&limit=25`,
    success: function (res) {
      if (res.result === 'success') {
        let posts = res.posts || [];
        $('#topic-post-box').empty();
        if (posts.length === 0) {
          $('#topic-post-box').html(`
            <div class="text-center py-12 px-6 bg-surface-container-lowest rounded-xl shadow-sm my-2">
              <span class="material-symbols-outlined text-[44px] text-outline-variant mb-2 block mx-auto">tag</span>
              <h3 class="font-headline-sm text-[17px] font-bold text-on-surface mb-1">Belum ada postingan</h3>
              <p class="font-body-sm text-secondary max-w-sm mx-auto mb-4 leading-relaxed">
                Belum ada yang membuat postingan dengan hashtag #${escapeHtml(tag)}. Jadilah yang pertama!
              </p>
            </div>
          `);
          return;
        }

        for (let i = 0; i < posts.length; i++) {
          $('#topic-post-box').append(render_post_card(posts[i], true));
        }
      }
    },
    error: function (xhr) {
      handle_ajax_error(xhr, 'Gagal memuat postingan topik.');
    }
  });
}

function switch_topic_sort(tag, sort) {
  $('.topic-tab').removeClass('text-primary font-bold').addClass('text-on-surface-variant font-medium');
  $('.topic-tab .tab-indicator').addClass('hidden');

  let $activeBtn = $(`#topic-tab-${sort}`);
  $activeBtn.removeClass('text-on-surface-variant font-medium').addClass('text-primary font-bold');
  $activeBtn.find('.tab-indicator').removeClass('hidden');

  load_topic_posts(tag, sort);
}

function toggle_follow_simple(targetUsername, btnElement) {
  let $btn = $(btnElement);
  let isFollowing = $btn.text().trim().toLowerCase() === 'following';
  let endpoint = isFollowing ? `/api/users/${encodeURIComponent(targetUsername)}/unfollow` : `/api/users/${encodeURIComponent(targetUsername)}/follow`;

  $btn.prop('disabled', true);

  $.ajax({
    type: 'POST',
    url: endpoint,
    success: function (res) {
      if (res.result === 'success') {
        if (res.is_following) {
          $btn.removeClass('bg-primary-container text-on-primary hover:bg-primary')
            .addClass('bg-surface-container-high text-on-surface hover:bg-error-container hover:text-error')
            .text('Following');
        } else {
          $btn.removeClass('bg-surface-container-high text-on-surface hover:bg-error-container hover:text-error')
            .addClass('bg-primary-container text-on-primary hover:bg-primary')
            .text('Follow');
        }
      } else {
        alert(res.msg || 'Gagal mengubah status pertemanan.');
      }
    },
    error: function (xhr) {
      handle_ajax_error(xhr, 'Gagal mengubah status pertemanan.');
    },
    complete: function () {
      $btn.prop('disabled', false);
    }
  });
}

function execute_explore_search(query) {
  query = (query || '').trim();
  if (!query) {
    $('#search-results-section').addClass('hidden');
    // Restore current active tab
    switch_explore_tab(window.currentExploreTab || 'trending');
    return;
  }

  $('#search-query-display').text(`"${query}"`);
  $('#search-results-section').removeClass('hidden');
  $('#period-chips-container').addClass('hidden');
  $('#explore-post-box').addClass('hidden');
  $('#explore-topics-box').addClass('hidden');
  $('#explore-people-box').addClass('hidden');

  $('#search-hashtags-box').addClass('hidden');
  $('#search-users-box').addClass('hidden');
  $('#search-posts-box').html(`
    <div class="text-center text-on-surface-variant py-8 font-body-sm">
      <i class="fa fa-spinner fa-spin text-xl text-primary mr-2"></i> Mencari...
    </div>
  `);

  $.ajax({
    type: 'GET',
    url: `/api/search?q=${encodeURIComponent(query)}&limit=20`,
    success: function (res) {
      if (res.result === 'success') {
        let hashtags = res.hashtags || [];
        let users = res.users || [];
        let posts = res.posts || [];

        // 1. Render Hashtags
        if (hashtags.length > 0) {
          let tagHtml = '';
          for (let i = 0; i < hashtags.length; i++) {
            let t = hashtags[i];
            tagHtml += `
              <a href="${t.url}" class="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full bg-secondary-container/60 hover:bg-secondary-container text-primary font-label-md text-label-md no-underline transition-colors">
                <span>${escapeHtml(t.display_tag)}</span>
                <span class="text-[11px] text-on-surface-variant">(${t.post_count})</span>
              </a>
            `;
          }
          $('#search-hashtags-list').html(tagHtml);
          $('#search-hashtags-box').removeClass('hidden');
        } else {
          $('#search-hashtags-box').addClass('hidden');
        }

        // 2. Render Users
        if (users.length > 0) {
          let userHtml = '';
          for (let i = 0; i < users.length; i++) {
            let u = users[i];
            let avatarUrl = sanitizeAvatarUrl(u.profile_pic_real);
            let followBtn = '';
            if (!u.is_mine) {
              let btnClass = u.is_following
                ? 'bg-surface-container-high text-on-surface hover:bg-error-container hover:text-error'
                : 'bg-primary-container text-on-primary hover:bg-primary';
              let btnText = u.is_following ? 'Following' : 'Follow';
              followBtn = `
                <button type="button"
                        class="px-3.5 py-1 rounded-full ${btnClass} font-label-sm text-label-sm transition-all border-0 cursor-pointer shrink-0"
                        onclick="toggle_follow_simple('${escapeHtml(u.username)}', this)">
                  ${btnText}
                </button>
              `;
            }
            userHtml += `
              <div class="py-2.5 first:pt-0 last:pb-0 flex items-center justify-between gap-3">
                <a href="/user/${encodeURIComponent(u.username)}" class="flex items-center gap-3 min-w-0 no-underline text-inherit group">
                  <img src="${avatarUrl}" class="w-10 h-10 rounded-full object-cover shrink-0" onerror="this.src='/static/profile_pics/profile_placeholder.png'"/>
                  <div class="flex flex-col min-w-0">
                    <div class="flex items-center gap-1.5 flex-wrap">
                      <span class="font-label-md font-bold text-on-surface group-hover:underline truncate">${escapeHtml(u.profile_name)}</span>
                      <span class="font-caption text-on-surface-variant truncate">@${escapeHtml(u.username)}</span>
                    </div>
                    <span class="font-caption text-on-surface-variant">${u.follower_count || 0} followers</span>
                  </div>
                </a>
                ${followBtn}
              </div>
            `;
          }
          $('#search-users-list').html(userHtml);
          $('#search-users-box').removeClass('hidden');
        } else {
          $('#search-users-box').addClass('hidden');
        }

        // 3. Render Posts
        $('#search-posts-box').empty();
        if (posts.length > 0) {
          for (let i = 0; i < posts.length; i++) {
            $('#search-posts-box').append(render_post_card(posts[i], true));
          }
        }

        // If all 3 empty:
        if (hashtags.length === 0 && users.length === 0 && posts.length === 0) {
          $('#search-posts-box').html(`
            <div class="text-center py-12 px-6 bg-surface-container-lowest rounded-xl shadow-sm my-2">
              <span class="material-symbols-outlined text-[44px] text-outline-variant mb-2 block mx-auto">search_off</span>
              <h3 class="font-headline-sm text-[17px] font-bold text-on-surface mb-1">Tidak ada hasil ditemukan</h3>
              <p class="font-body-sm text-secondary max-w-sm mx-auto mb-4 leading-relaxed">
                Tidak ada topik, pengguna, atau postingan yang cocok dengan "${escapeHtml(query)}".
              </p>
            </div>
          `);
        }
      }
    },
    error: function (xhr) {
      handle_ajax_error(xhr, 'Gagal melakukan pencarian.');
    }
  });
}

// ==========================================
// RICH MEDIA POST COMPOSER, DRAFTS & AUTOSAVE
// ==========================================

window.composerImages = [];
window.composerExistingImages = [];
const COMPOSER_MAX_IMAGES = 4;
const COMPOSER_MAX_SIZE_BYTES = 5 * 1024 * 1024;
const COMPOSER_ALLOWED_EXTS = ['jpg', 'jpeg', 'png', 'webp'];
const COMPOSER_ALLOWED_MIMES = ['image/jpeg', 'image/png', 'image/webp'];
const AUTOSAVE_DEBOUNCE_MS = 2000;

function _generate_client_draft_key() {
  return 'dk_' + Date.now() + '_' + Math.random().toString(36).slice(2, 10);
}

window.draftState = {
  draftId: null,
  version: 0,
  clientDraftKey: _generate_client_draft_key(),
  seq: 0,
  latestAppliedSeq: 0,
  isSaving: false,
  inFlightCreate: false,
  pendingAfterCreate: false,
  hasUnsavedChanges: false,
  lastSavedSignature: '',
  timer: null,
  username: ''
};

function _get_draft_storage_key() {
  const uname = window.draftState.username || ($('#post-composer').attr('data-username') || 'anon');
  return `sweeter_active_draft_${uname}`;
}

function _persist_local_draft_state() {
  try {
    const key = _get_draft_storage_key();
    const content = ($('#post-textarea').val() || '');
    if (!window.draftState.draftId && !content.trim()) {
      localStorage.removeItem(key);
      return;
    }
    localStorage.setItem(key, JSON.stringify({
      draftId: window.draftState.draftId,
      content: content,
      updatedAt: Date.now()
    }));
  } catch (e) { }
}

function _clear_local_draft_state() {
  try {
    localStorage.removeItem(_get_draft_storage_key());
  } catch (e) { }
}

function _sync_draft_url_param(draftId) {
  try {
    const url = new URL(window.location.href);
    if (draftId) {
      url.searchParams.set('draft_id', draftId);
      url.searchParams.delete('new_draft');
    } else {
      url.searchParams.delete('draft_id');
      url.searchParams.delete('new_draft');
    }
    window.history.replaceState({}, '', url.toString());
  } catch (e) { }
}

function compute_composer_signature() {
  const content = ($('#post-textarea').val() || '').trim();
  const kept = window.composerExistingImages.map(img => img.filename).join(',');
  const pending = window.composerImages.map(item => `${item.id}:${item.file.name}:${item.file.size}`).join(',');
  return `${content}||${kept}||${pending}`;
}

function _format_hhmm(isoStr) {
  try {
    const d = isoStr ? new Date(isoStr) : new Date();
    if (isNaN(d.getTime())) return '';
    return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  } catch (e) {
    return '';
  }
}

function update_autosave_status(state, detail) {
  const $el = $('#draft-autosave-status');
  if (!$el.length) return;

  if (state === 'idle') {
    $el.html('').removeClass('text-error text-primary text-amber-700');
  } else if (state === 'unsaved') {
    $el.html('<span class="w-1.5 h-1.5 rounded-full bg-amber-600 inline-block"></span><span>Perubahan belum disimpan</span>')
      .removeClass('text-error text-primary').addClass('text-amber-700');
  } else if (state === 'saving') {
    $el.html('<i class="fa fa-spinner fa-spin text-[11px]"></i><span>Menyimpan...</span>')
      .removeClass('text-error text-amber-700').addClass('text-primary');
  } else if (state === 'saved') {
    const timeLabel = detail ? ` · ${escapeHtml(detail)}` : '';
    $el.html(`<span class="w-1.5 h-1.5 rounded-full bg-emerald-600 inline-block"></span><span>Tersimpan${timeLabel}</span>`)
      .removeClass('text-error text-amber-700').addClass('text-on-surface-variant');
  } else if (state === 'error') {
    $el.html('<span class="material-symbols-outlined text-[14px]">error_outline</span><span>Gagal menyimpan</span> <button type="button" onclick="save_draft_manual()" class="underline border-0 bg-transparent text-error cursor-pointer p-0 font-semibold ml-1">Coba lagi</button>')
      .removeClass('text-primary text-amber-700').addClass('text-error');
  }
}

function show_composer_error(msg) {
  $('#post-composer-error-text').text(msg);
  $('#post-composer-error').removeClass('hidden');
}

function hide_composer_error() {
  $('#post-composer-error').addClass('hidden');
  $('#post-composer-error-text').text('');
}

function render_composer_previews() {
  const $container = $('#post-image-preview-container');
  const $grid = $('#post-image-preview-grid');
  const $countLabel = $('#post-image-count-label');
  const totalCount = window.composerExistingImages.length + window.composerImages.length;

  if (totalCount === 0) {
    $container.addClass('hidden');
    $grid.empty();
    $countLabel.text(`0 / ${COMPOSER_MAX_IMAGES} gambar dipilih`);
    $('#post-image-btn').prop('disabled', false).removeClass('opacity-50 cursor-not-allowed');
    return;
  }

  $countLabel.text(`${totalCount} / ${COMPOSER_MAX_IMAGES} gambar dipilih`);
  $grid.empty();

  window.composerExistingImages.forEach((img, index) => {
    const safeUrl = escapeHtml(sanitizePostImageUrl(img.url));
    const safeFname = escapeHtml(img.filename);
    const $card = $(`
      <div class="composer-preview-item" data-existing-filename="${safeFname}">
        <img src="${safeUrl}" alt="Gambar tersimpan ${index + 1}"/>
        <button type="button"
                class="composer-preview-remove"
                aria-label="Hapus gambar ${index + 1}"
                title="Hapus gambar"
                onclick="remove_composer_existing_image('${safeFname}')">&times;</button>
      </div>
    `);
    $grid.append($card);
  });

  window.composerImages.forEach((item, index) => {
    const $card = $(`
      <div class="composer-preview-item" data-image-id="${escapeHtml(item.id)}">
        <img src="${item.objectUrl}" alt="Preview ${index + 1}"/>
        <button type="button"
                class="composer-preview-remove"
                aria-label="Hapus gambar baru ${index + 1}"
                title="Hapus gambar"
                onclick="remove_composer_image('${escapeHtml(item.id)}')">&times;</button>
      </div>
    `);
    $grid.append($card);
  });

  $container.removeClass('hidden');
  if (totalCount >= COMPOSER_MAX_IMAGES) {
    $('#post-image-btn').prop('disabled', true).addClass('opacity-50 cursor-not-allowed');
  } else {
    $('#post-image-btn').prop('disabled', false).removeClass('opacity-50 cursor-not-allowed');
  }
}

function remove_composer_existing_image(filename) {
  window.composerExistingImages = window.composerExistingImages.filter(img => img.filename !== filename);
  hide_composer_error();
  render_composer_previews();
  schedule_draft_autosave();
}

function remove_composer_image(itemId) {
  const idx = window.composerImages.findIndex(x => x.id === itemId);
  if (idx !== -1) {
    const removed = window.composerImages[idx];
    if (removed.objectUrl) {
      try { URL.revokeObjectURL(removed.objectUrl); } catch (e) { }
    }
    window.composerImages.splice(idx, 1);
  }
  hide_composer_error();
  render_composer_previews();
  schedule_draft_autosave();
}

function clear_composer_images(skipAutosave = false) {
  window.composerImages.forEach(item => {
    if (item.objectUrl) {
      try { URL.revokeObjectURL(item.objectUrl); } catch (e) { }
    }
  });
  window.composerImages = [];
  window.composerExistingImages = [];
  const fileInput = document.getElementById('post-image-input');
  if (fileInput) fileInput.value = '';
  render_composer_previews();
  if (!skipAutosave && window.draftState.draftId) {
    schedule_draft_autosave();
  }
}

function reset_composer_draft_mode() {
  if (window.draftState.timer) {
    clearTimeout(window.draftState.timer);
    window.draftState.timer = null;
  }
  window.draftState.latestAppliedSeq = ++window.draftState.seq;
  window.draftState.draftId = null;
  window.draftState.version = 0;
  window.draftState.clientDraftKey = _generate_client_draft_key();
  window.draftState.hasUnsavedChanges = false;
  window.draftState.lastSavedSignature = '';
  window.draftState.inFlightCreate = false;
  window.draftState.pendingAfterCreate = false;

  $('#post-textarea').val('');
  clear_composer_images(true);
  if (typeof toggle_composer_poll_mode === 'function') {
    toggle_composer_poll_mode(false);
  }
  hide_composer_error();
  $('#editing-draft-banner').addClass('hidden');
  update_autosave_status('idle');
  _clear_local_draft_state();
  _sync_draft_url_param(null);
}

function schedule_draft_autosave() {
  if (!$('#post-composer').length) return;

  _persist_local_draft_state();

  const content = ($('#post-textarea').val() || '').trim();
  const hasAny = Boolean(content || window.composerExistingImages.length || window.composerImages.length);
  const sig = compute_composer_signature();

  if (!hasAny) {
    if (window.draftState.timer) {
      clearTimeout(window.draftState.timer);
      window.draftState.timer = null;
    }
    if (!window.draftState.draftId) {
      window.draftState.hasUnsavedChanges = false;
      update_autosave_status('idle');
    } else {
      window.draftState.hasUnsavedChanges = true;
      update_autosave_status('unsaved');
    }
    return;
  }

  if (sig === window.draftState.lastSavedSignature) {
    window.draftState.hasUnsavedChanges = false;
    return;
  }

  window.draftState.hasUnsavedChanges = true;
  update_autosave_status('unsaved');

  if (window.draftState.timer) {
    clearTimeout(window.draftState.timer);
  }
  window.draftState.timer = setTimeout(function () {
    window.draftState.timer = null;
    save_draft_now({ manual: false });
  }, AUTOSAVE_DEBOUNCE_MS);
}

function save_draft_manual() {
  hide_composer_error();
  save_draft_now({ manual: true });
}

function save_draft_now(options = {}) {
  const isManual = Boolean(options.manual);
  if (window.draftState.timer) {
    clearTimeout(window.draftState.timer);
    window.draftState.timer = null;
  }

  const content = ($('#post-textarea').val() || '').trim();
  const hasAny = Boolean(content || window.composerExistingImages.length || window.composerImages.length);

  if (!hasAny) {
    if (isManual) {
      show_composer_error('Tulis isi postingan atau pilih minimal satu gambar untuk disimpan sebagai draft.');
      $('#post-textarea').focus();
    }
    return;
  }

  if (content.length > 5000) {
    if (isManual) {
      show_composer_error('Panjang draft maksimal 5.000 karakter.');
    }
    update_autosave_status('error');
    return;
  }

  const sig = compute_composer_signature();
  if (!isManual && sig === window.draftState.lastSavedSignature && window.draftState.draftId) {
    window.draftState.hasUnsavedChanges = false;
    return;
  }

  // Cegah duplikasi pembuatan draft ketika request create pertama masih berjalan
  if (!window.draftState.draftId && window.draftState.inFlightCreate) {
    window.draftState.pendingAfterCreate = true;
    return;
  }

  const reqSeq = ++window.draftState.seq;
  const isCreating = !window.draftState.draftId;
  if (isCreating) {
    window.draftState.inFlightCreate = true;
  }

  window.draftState.isSaving = true;
  update_autosave_status('saving');

  const $saveBtn = $('#post-save-draft-btn');
  if (isManual && $saveBtn.length) {
    $saveBtn.prop('disabled', true).addClass('opacity-75');
  }

  const uploadedItemIds = window.composerImages.map(x => x.id);
  const fd = new FormData();
  fd.append('content', content);
  fd.append('keep_images', JSON.stringify(window.composerExistingImages.map(img => img.filename)));
  fd.append('client_seq', String(reqSeq));
  fd.append('client_draft_key', window.draftState.clientDraftKey);
  if (!isCreating) {
    fd.append('version', String(window.draftState.version));
  }
  window.composerImages.forEach(item => {
    fd.append('images', item.file);
  });

  const url = isCreating ? '/api/drafts' : `/api/drafts/${encodeURIComponent(window.draftState.draftId)}`;
  const method = isCreating ? 'POST' : 'PUT';

  $.ajax({
    type: method,
    url: url,
    data: fd,
    contentType: false,
    processData: false,
    success: function (res) {
      if (isCreating) {
        window.draftState.inFlightCreate = false;
      }

      // Abaikan respons request lama yang datang terlambat (out-of-order protection)
      if (reqSeq < window.draftState.latestAppliedSeq) {
        return;
      }

      if (res.result === 'success' && res.draft) {
        window.draftState.latestAppliedSeq = reqSeq;
        window.draftState.draftId = res.draft._id;
        window.draftState.version = res.draft.version || 1;

        // Sinkronkan gambar yang baru terunggah dari composerImages ke composerExistingImages
        if (uploadedItemIds.length > 0) {
          const uploadedSet = new Set(uploadedItemIds);
          window.composerImages = window.composerImages.filter(item => {
            if (uploadedSet.has(item.id)) {
              if (item.objectUrl) {
                try { URL.revokeObjectURL(item.objectUrl); } catch (e) { }
              }
              return false;
            }
            return true;
          });
          window.composerExistingImages = Array.isArray(res.draft.images) ? res.draft.images : [];
          render_composer_previews();
        }

        const currentSig = compute_composer_signature();
        if (reqSeq === window.draftState.seq) {
          window.draftState.lastSavedSignature = currentSig;
          window.draftState.hasUnsavedChanges = false;
          update_autosave_status('saved', _format_hhmm(res.draft.last_saved_at));
        } else {
          // Ada perubahan lebih baru yang diketik selama request berjalan
          window.draftState.hasUnsavedChanges = true;
          update_autosave_status('unsaved');
        }

        $('#editing-draft-banner').removeClass('hidden');
        _sync_draft_url_param(res.draft._id);
        _persist_local_draft_state();
        fetch_drafts_count();

        if (window.draftState.pendingAfterCreate || reqSeq < window.draftState.seq) {
          window.draftState.pendingAfterCreate = false;
          save_draft_now({ manual: false });
        }
      } else {
        update_autosave_status('error');
        if (isManual) show_composer_error(res.msg || 'Gagal menyimpan draft.');
      }
    },
    error: function (xhr) {
      if (isCreating) {
        window.draftState.inFlightCreate = false;
      }
      if (xhr.status === 401) {
        window.location.href = '/login';
        return;
      }
      // Jika stale sequence/version ditolak 409, abaikan jika sudah ada request lebih baru
      if (xhr.status === 409 && reqSeq < window.draftState.seq) {
        return;
      }
      update_autosave_status('error');
      const msg = (xhr.responseJSON && xhr.responseJSON.msg) ? xhr.responseJSON.msg : 'Gagal menyimpan draft.';
      if (isManual) {
        show_composer_error(msg);
      }
    },
    complete: function () {
      if (reqSeq === window.draftState.seq) {
        window.draftState.isSaving = false;
      }
      if (isManual && $saveBtn.length) {
        $saveBtn.prop('disabled', false).removeClass('opacity-75');
      }
    }
  });
}

function load_draft_into_composer(draftId, fallbackContent = '') {
  if (!draftId) return;
  $.ajax({
    type: 'GET',
    url: `/api/drafts/${encodeURIComponent(draftId)}`,
    success: function (res) {
      if (res.result === 'success' && res.draft) {
        const d = res.draft;
        clear_composer_images(true);
        window.draftState.draftId = d._id;
        window.draftState.version = d.version || 1;
        window.draftState.clientDraftKey = d.client_draft_key || _generate_client_draft_key();
        window.draftState.hasUnsavedChanges = false;
        window.composerExistingImages = Array.isArray(d.images) ? d.images.map(img => ({ ...img })) : [];

        $('#post-textarea').val(d.content || '');
        render_composer_previews();
        window.draftState.lastSavedSignature = compute_composer_signature();

        $('#editing-draft-banner').removeClass('hidden');
        update_autosave_status('saved', _format_hhmm(d.last_saved_at || d.updated_at));
        _sync_draft_url_param(d._id);
        _persist_local_draft_state();
      }
    },
    error: function (xhr) {
      // Jika draft sudah dihapus atau tidak tersedia, bersihkan referensi lokal dengan aman
      _clear_local_draft_state();
      _sync_draft_url_param(null);
      if (xhr.status === 404 || xhr.status === 403) {
        if (fallbackContent && fallbackContent.trim()) {
          $('#post-textarea').val(fallbackContent);
          schedule_draft_autosave();
        }
      }
    }
  });
}

function submit_rich_post() {
  hide_composer_error();
  if (window.draftState.timer) {
    clearTimeout(window.draftState.timer);
    window.draftState.timer = null;
  }
  // Naikkan latestAppliedSeq agar response autosave lama tidak menimpa/mengubah state setelah publish
  window.draftState.latestAppliedSeq = ++window.draftState.seq;

  const content = ($('#post-textarea').val() || '').trim();
  const totalImages = window.composerExistingImages.length + window.composerImages.length;

  if (window.composerPollMode) {
    submit_composer_poll(content, totalImages);
    return;
  }

  if (!content && totalImages === 0) {
    show_composer_error('Tulis isi postingan atau pilih minimal satu gambar.');
    $('#post-textarea').focus();
    return;
  }

  if (content.length > 5000) {
    show_composer_error('Panjang postingan maksimal 5.000 karakter.');
    return;
  }

  if (totalImages > COMPOSER_MAX_IMAGES) {
    show_composer_error(`Maksimal ${COMPOSER_MAX_IMAGES} gambar per postingan.`);
    return;
  }

  const $btn = $('#post-submit-btn');
  const originalHtml = $btn.html();
  $btn.prop('disabled', true).addClass('opacity-75 cursor-not-allowed')
    .html('<i class="fa fa-spinner fa-spin text-[13px]"></i><span>Mengunggah...</span>');

  const activeDraftId = window.draftState.draftId;
  const selectedCommunityId = ($('#post-community-select').val() || '').trim();
  const formData = new FormData();
  formData.append('date_give', new Date().toISOString());

  let targetUrl = '/posting';
  if (activeDraftId && !selectedCommunityId) {
    targetUrl = `/api/drafts/${encodeURIComponent(activeDraftId)}/publish`;
    formData.append('content', content);
    formData.append('keep_images', JSON.stringify(window.composerExistingImages.map(img => img.filename)));
  } else {
    formData.append('comment_give', content);
    if (selectedCommunityId) {
      formData.append('community_id', selectedCommunityId);
    }
  }

  window.composerImages.forEach(item => {
    formData.append('images', item.file);
  });

  $.ajax({
    type: 'POST',
    url: targetUrl,
    data: formData,
    contentType: false,
    processData: false,
    success: function (response) {
      if (response.result === 'success') {
        reset_composer_draft_mode();
        fetch_drafts_count();
        get_posts('', window.currentFeedTab || 'following', '', false);
      } else {
        show_composer_error(response.msg || 'Gagal membuat postingan.');
      }
    },
    error: function (xhr) {
      if (xhr.status === 401) {
        window.location.href = '/login';
        return;
      }
      let msg = 'Terjadi kesalahan saat mengunggah postingan.';
      if (xhr.responseJSON && xhr.responseJSON.msg) {
        msg = xhr.responseJSON.msg;
      }
      show_composer_error(msg);
    },
    complete: function () {
      $btn.prop('disabled', false).removeClass('opacity-75 cursor-not-allowed').html(originalHtml);
    }
  });
}

function init_rich_post_composer() {
  window.draftState.username = $('#post-composer').attr('data-username') || '';

  const $fileInput = $('#post-image-input');
  if ($fileInput.length) {
    $fileInput.on('change', function () {
      const files = Array.from(this.files || []);
      // Reset agar user bisa memilih ulang file yang sama setelah dihapus
      this.value = '';
      if (!files.length) return;

      hide_composer_error();
      const errors = [];

      for (let i = 0; i < files.length; i++) {
        const file = files[i];
        if ((window.composerExistingImages.length + window.composerImages.length) >= COMPOSER_MAX_IMAGES) {
          errors.push(`Maksimal ${COMPOSER_MAX_IMAGES} gambar dalam satu postingan.`);
          break;
        }
        const ext = (file.name.split('.').pop() || '').toLowerCase();
        if (!COMPOSER_ALLOWED_EXTS.includes(ext) || (file.type && !COMPOSER_ALLOWED_MIMES.includes(file.type))) {
          errors.push(`Format "${file.name}" tidak didukung (gunakan JPG, JPEG, PNG, atau WebP).`);
          continue;
        }
        if (file.size <= 0) {
          errors.push(`File "${file.name}" kosong.`);
          continue;
        }
        if (file.size > COMPOSER_MAX_SIZE_BYTES) {
          errors.push(`Ukuran "${file.name}" melebihi batas 5 MB.`);
          continue;
        }

        const objectUrl = URL.createObjectURL(file);
        window.composerImages.push({
          id: 'img_' + Date.now() + '_' + Math.random().toString(36).slice(2, 8),
          file: file,
          objectUrl: objectUrl
        });
      }

      if (errors.length) {
        show_composer_error(errors[0]);
      }
      render_composer_previews();
      schedule_draft_autosave();
    });
  }

  $('#post-textarea').on('input', function () {
    schedule_draft_autosave();
  });

  $('#post-submit-btn').off('click').on('click', function () {
    submit_rich_post();
  });

  // Pulihkan draft dari ?draft_id= atau localStorage saat halaman dimuat ulang
  const urlParams = new URLSearchParams(window.location.search);
  const draftIdParam = urlParams.get('draft_id');
  const newDraftParam = urlParams.get('new_draft');
  const openScheduleParam = urlParams.get('open_schedule');

  if (newDraftParam === '1') {
    reset_composer_draft_mode();
  } else if (draftIdParam) {
    load_draft_into_composer(draftIdParam);
  } else {
    try {
      const savedRaw = localStorage.getItem(_get_draft_storage_key());
      if (savedRaw) {
        const saved = JSON.parse(savedRaw);
        if (saved && saved.draftId) {
          load_draft_into_composer(saved.draftId, saved.content || '');
        } else if (saved && saved.content && saved.content.trim()) {
          $('#post-textarea').val(saved.content);
          schedule_draft_autosave();
        }
      }
    } catch (e) { }
  }

  if (openScheduleParam === '1') {
    toggle_composer_schedule_mode(true);
  }

  $(window).on('beforeunload', function (e) {
    if (window.draftState.hasUnsavedChanges || window.draftState.isSaving) {
      e.preventDefault();
      e.returnValue = '';
    }
    window.composerImages.forEach(item => {
      if (item.objectUrl) {
        try { URL.revokeObjectURL(item.objectUrl); } catch (err) { }
      }
    });
  });
}

// ==========================================
// DRAFT MANAGEMENT PAGE & BADGES
// ==========================================

window.draftsNextCursor = null;
window.draftsHasMore = false;
window.draftsLoading = false;

function update_drafts_badges(count) {
  const num = parseInt(count || '0', 10);
  const display = num > 99 ? '99+' : String(num);
  ['#nav-drafts-badge', '#header-drafts-badge'].forEach(sel => {
    const $b = $(sel);
    if (!$b.length) return;
    if (num > 0) {
      $b.text(display).removeClass('hidden');
    } else {
      $b.addClass('hidden');
    }
  });
  const $pageCount = $('#draft-count-display');
  if ($pageCount.length) {
    $pageCount.text(num);
  }
}

function fetch_drafts_count() {
  $.ajax({
    type: 'GET',
    url: '/api/drafts/count',
    success: function (res) {
      if (res && res.result === 'success') {
        update_drafts_badges(res.draft_count);
      }
    }
  });
}

$(document).ready(function () {
  if ($('#nav-drafts-badge').length || $('#header-drafts-badge').length) {
    fetch_drafts_count();
  }
});

function render_empty_drafts() {
  $('#drafts-box').html(`
    <div class="text-center py-14 px-6 bg-surface-container-lowest rounded-xl shadow-sm my-2" id="drafts-empty-state">
      <span class="material-symbols-outlined text-[46px] text-outline-variant mb-2 block mx-auto">drafts</span>
      <h3 class="font-headline-sm text-[17px] font-bold text-on-surface mb-1">Belum ada draft tersimpan</h3>
      <p class="font-body-sm text-secondary max-w-sm mx-auto mb-4 leading-relaxed">
        Saat Anda menulis di beranda dan menyimpannya (atau otomatis tersimpan), draft akan muncul di sini.
      </p>
      <a href="/?new_draft=1" class="inline-block px-5 py-2 rounded-full bg-primary-container text-on-primary font-label-md text-label-md hover:bg-primary transition-all border-0 cursor-pointer shadow-sm no-underline">
        Tulis Postingan Baru
      </a>
    </div>
  `);
}

function render_draft_card(draft) {
  const id = escapeHtml(draft._id);
  const rawContent = draft.content || '';
  const contentHtml = rawContent
    ? `<p class="font-body-md text-body-md text-on-surface mb-space-sm leading-relaxed whitespace-pre-wrap line-clamp-6">${escapeHtml(rawContent)}</p>`
    : `<p class="font-body-sm text-body-sm text-on-surface-variant italic mb-space-sm">(Draft berisi gambar tanpa teks)</p>`;

  const imagesHtml = render_post_images_html(draft.images || [], `draft-${draft._id}`, true);
  const updatedStr = draft.updated_at ? new Date(draft.updated_at).toLocaleString('id-ID') : '-';
  const createdStr = draft.created_at ? new Date(draft.created_at).toLocaleString('id-ID') : '-';

  return `
    <article class="bg-surface-container-lowest rounded-xl p-space-md shadow-sm border border-outline-variant/25 transition-all hover:shadow-md" id="draft-card-${id}">
      <div class="flex items-center justify-between gap-2 mb-space-sm">
        <div class="flex items-center gap-2 flex-wrap">
          <span class="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full bg-secondary-container text-on-secondary-container font-label-sm text-label-sm font-semibold">
            <span class="material-symbols-outlined text-[14px]">drafts</span>
            <span>Draft</span>
          </span>
          <span class="font-caption text-caption text-on-surface-variant">Diperbarui: ${escapeHtml(updatedStr)}</span>
        </div>
        <span class="font-caption text-caption text-outline hidden sm:inline">Dibuat: ${escapeHtml(createdStr)}</span>
      </div>

      ${contentHtml}
      ${imagesHtml}

      <div class="flex items-center justify-end gap-space-xs pt-space-sm mt-space-xs border-t border-surface-container-high/70 flex-wrap">
        <a href="/?draft_id=${encodeURIComponent(draft._id)}"
           class="px-space-md py-1.5 rounded-full bg-surface-container hover:bg-surface-container-high text-on-surface font-label-sm text-label-sm transition-colors no-underline flex items-center gap-1">
          <span class="material-symbols-outlined text-[16px]">edit</span>
          <span>Lanjutkan Mengedit</span>
        </a>
        <a href="/?draft_id=${encodeURIComponent(draft._id)}&open_schedule=1"
           class="px-space-md py-1.5 rounded-full bg-secondary-container hover:bg-primary-fixed text-on-secondary-container font-label-sm text-label-sm transition-colors no-underline flex items-center gap-1">
          <span class="material-symbols-outlined text-[16px]">schedule_send</span>
          <span>Jadwalkan</span>
        </a>
        <button type="button"
                onclick="delete_draft_item('${id}')"
                class="px-space-md py-1.5 rounded-full bg-error-container/70 hover:bg-error-container text-on-error-container font-label-sm text-label-sm transition-colors border-0 cursor-pointer flex items-center gap-1">
          <span class="material-symbols-outlined text-[16px]">delete</span>
          <span>Hapus</span>
        </button>
        <button type="button"
                id="btn-publish-draft-${id}"
                onclick="publish_draft_item('${id}')"
                class="px-space-md py-1.5 rounded-full bg-primary-container hover:bg-primary text-on-primary font-label-sm text-label-sm transition-colors border-0 cursor-pointer shadow-sm flex items-center gap-1">
          <span class="material-symbols-outlined text-[16px]">send</span>
          <span>Publikasikan</span>
        </button>
      </div>
    </article>
  `;
}

function load_drafts(cursor = '', append = false) {
  if (window.draftsLoading) return;
  window.draftsLoading = true;

  if (append) {
    $('#drafts-loading').removeClass('hidden');
    $('#drafts-load-more-btn').prop('disabled', true).html('<i class="fa fa-spinner fa-spin mr-1"></i> Memuat...');
  } else {
    $('#drafts-load-more-container').addClass('hidden');
    $('#drafts-box').html(`
      <div class="text-center text-on-surface-variant py-8 font-body-sm">
        <i class="fa fa-spinner fa-spin text-xl text-primary mr-2"></i> Memuat daftar draft…
      </div>
    `);
  }

  let url = '/api/drafts?limit=20';
  if (cursor) {
    url += `&cursor=${encodeURIComponent(cursor)}`;
  }

  $.ajax({
    type: 'GET',
    url: url,
    success: function (res) {
      if (res.result === 'success') {
        const drafts = res.drafts || [];
        window.draftsNextCursor = res.next_cursor;
        window.draftsHasMore = Boolean(res.has_more);
        update_drafts_badges(res.total_count);

        if (!append) $('#drafts-box').empty();
        if (!drafts.length) {
          if (!append) render_empty_drafts();
          $('#drafts-load-more-container').addClass('hidden');
          return;
        }

        drafts.forEach(d => {
          $('#drafts-box').append(render_draft_card(d));
        });

        if (window.draftsHasMore) {
          $('#drafts-load-more-container').removeClass('hidden');
          $('#drafts-load-more-btn').prop('disabled', false).html('Muat Lebih Banyak');
        } else {
          $('#drafts-load-more-container').addClass('hidden');
        }
      } else {
        handle_ajax_error(null, res.msg || 'Gagal memuat daftar draft.');
      }
    },
    error: function (xhr) {
      handle_ajax_error(xhr, 'Gagal memuat daftar draft.');
    },
    complete: function () {
      window.draftsLoading = false;
      $('#drafts-loading').addClass('hidden');
    }
  });
}

function load_more_drafts() {
  if (window.draftsLoading || !window.draftsHasMore || !window.draftsNextCursor) return;
  load_drafts(window.draftsNextCursor, true);
}

function delete_draft_item(draftId) {
  if (!confirm('Apakah Anda yakin ingin menghapus draft ini secara permanen?')) {
    return;
  }

  $.ajax({
    type: 'DELETE',
    url: `/api/drafts/${encodeURIComponent(draftId)}`,
    success: function (res) {
      if (res.result === 'success') {
        $(`#draft-card-${draftId}`).fadeOut(250, function () {
          $(this).remove();
          if ($('#drafts-box > article').length === 0) {
            render_empty_drafts();
          }
        });
        fetch_drafts_count();
      } else {
        alert(res.msg || 'Gagal menghapus draft.');
      }
    },
    error: function (xhr) {
      handle_ajax_error(xhr, 'Gagal menghapus draft.');
    }
  });
}

function publish_draft_item(draftId) {
  const $btn = $(`#btn-publish-draft-${draftId}`);
  const origHtml = $btn.html();
  $btn.prop('disabled', true).addClass('opacity-75').html('<i class="fa fa-spinner fa-spin text-[12px]"></i><span>Menerbitkan...</span>');

  $.ajax({
    type: 'POST',
    url: `/api/drafts/${encodeURIComponent(draftId)}/publish`,
    success: function (res) {
      if (res.result === 'success') {
        $(`#draft-card-${draftId}`).fadeOut(250, function () {
          $(this).remove();
          if ($('#drafts-box > article').length === 0) {
            render_empty_drafts();
          }
        });
        fetch_drafts_count();
      } else {
        $btn.prop('disabled', false).removeClass('opacity-75').html(origHtml);
        alert(res.msg || 'Gagal memublikasikan draft.');
      }
    },
    error: function (xhr) {
      $btn.prop('disabled', false).removeClass('opacity-75').html(origHtml);
      handle_ajax_error(xhr, 'Gagal memublikasikan draft.');
    }
  });
}

// ==========================================
// IMAGE VIEWER / LIGHTBOX
// ==========================================

window.lightboxState = {
  images: [],
  index: 0,
  isOpen: false
};

function ensure_lightbox_dom() {
  if ($('#sweeter-lightbox').length) return;
  const html = `
    <div id="sweeter-lightbox" class="sweeter-lightbox hidden" role="dialog" aria-modal="true" aria-label="Image Viewer" onclick="handle_lightbox_backdrop_click(event)">
      <div id="sweeter-lightbox-counter" class="sweeter-lightbox-counter hidden">1 / 1</div>
      <button type="button" id="sweeter-lightbox-close" class="sweeter-lightbox-btn sweeter-lightbox-close" aria-label="Tutup viewer" onclick="close_image_lightbox()">
        <span class="material-symbols-outlined text-[24px]">close</span>
      </button>
      <button type="button" id="sweeter-lightbox-prev" class="sweeter-lightbox-btn sweeter-lightbox-prev hidden" aria-label="Gambar sebelumnya" onclick="lightbox_prev(event)">
        <span class="material-symbols-outlined text-[28px]">chevron_left</span>
      </button>
      <div class="sweeter-lightbox-content" id="sweeter-lightbox-content">
        <img id="sweeter-lightbox-img" class="sweeter-lightbox-img" src="" alt="Preview gambar" onerror="handle_lightbox_image_error()"/>
        <div id="sweeter-lightbox-fallback" class="hidden post-image-fallback bg-surface-container-lowest p-8 rounded-xl">
          <span class="material-symbols-outlined text-[36px]">broken_image</span>
          <span>Gambar gagal dimuat atau tidak tersedia</span>
        </div>
      </div>
      <button type="button" id="sweeter-lightbox-next" class="sweeter-lightbox-btn sweeter-lightbox-next hidden" aria-label="Gambar berikutnya" onclick="lightbox_next(event)">
        <span class="material-symbols-outlined text-[28px]">chevron_right</span>
      </button>
    </div>
  `;
  $('body').append(html);
}

function render_lightbox_slide() {
  const images = window.lightboxState.images;
  const idx = window.lightboxState.index;
  if (!images || !images.length) return;

  const current = images[idx];
  const $img = $('#sweeter-lightbox-img');
  const $fallback = $('#sweeter-lightbox-fallback');
  $fallback.addClass('hidden');
  $img.removeClass('hidden').attr('src', current.url);

  if (images.length > 1) {
    $('#sweeter-lightbox-counter').text(`${idx + 1} / ${images.length}`).removeClass('hidden');
    $('#sweeter-lightbox-prev').removeClass('hidden');
    $('#sweeter-lightbox-next').removeClass('hidden');
  } else {
    $('#sweeter-lightbox-counter').addClass('hidden');
    $('#sweeter-lightbox-prev').addClass('hidden');
    $('#sweeter-lightbox-next').addClass('hidden');
  }
}

function handle_lightbox_image_error() {
  $('#sweeter-lightbox-img').addClass('hidden');
  $('#sweeter-lightbox-fallback').removeClass('hidden');
}

function open_image_lightbox(galleryKey, startIndex, event) {
  if (event) {
    event.stopPropagation();
  }
  const images = (window.postImagesRegistry && window.postImagesRegistry[galleryKey]) || [];
  if (!images.length) return;

  ensure_lightbox_dom();
  window.lightboxState.images = images;
  window.lightboxState.index = Math.max(0, Math.min(startIndex || 0, images.length - 1));
  window.lightboxState.isOpen = true;

  render_lightbox_slide();
  $('#sweeter-lightbox').removeClass('hidden');
  $('body').css('overflow', 'hidden');
}

function close_image_lightbox() {
  window.lightboxState.isOpen = false;
  $('#sweeter-lightbox').addClass('hidden');
  $('#sweeter-lightbox-img').attr('src', '');
  $('body').css('overflow', '');
}

function lightbox_prev(event) {
  if (event) event.stopPropagation();
  const len = window.lightboxState.images.length;
  if (len <= 1) return;
  window.lightboxState.index = (window.lightboxState.index - 1 + len) % len;
  render_lightbox_slide();
}

function lightbox_next(event) {
  if (event) event.stopPropagation();
  const len = window.lightboxState.images.length;
  if (len <= 1) return;
  window.lightboxState.index = (window.lightboxState.index + 1) % len;
  render_lightbox_slide();
}

function handle_lightbox_backdrop_click(event) {
  if (event.target && (event.target.id === 'sweeter-lightbox' || event.target.id === 'sweeter-lightbox-content')) {
    close_image_lightbox();
  }
}

$(document).on('keydown', function (e) {
  if (!window.lightboxState || !window.lightboxState.isOpen) return;
  if (e.key === 'Escape') {
    e.stopImmediatePropagation();
    close_image_lightbox();
  } else if (e.key === 'ArrowLeft') {
    lightbox_prev();
  } else if (e.key === 'ArrowRight') {
    lightbox_next();
  }
});

// ==========================================
// SINGLE POST DETAIL LOADER
// ==========================================

function load_single_post_detail(postId) {
  if (!postId) return;
  $.ajax({
    type: 'GET',
    url: `/api/posts/${encodeURIComponent(postId)}`,
    success: function (res) {
      if (res.result === 'success' && res.post) {
        $('#post-box').html(render_post_card(res.post, true));
        toggle_comments(res.post._id);
      } else {
        $('#post-box').html('<div class="p-6 bg-surface-container-lowest rounded-xl text-center text-on-surface-variant">Postingan tidak ditemukan.</div>');
      }
    },
    error: function (xhr) {
      handle_ajax_error(xhr, 'Gagal memuat detail postingan.');
    }
  });
}

// ==========================================
// COMMUNITY / CIRCLES CONTROLLER
// ==========================================

window.currentCommunityTab = 'all';
window.communitiesNextCursor = null;
window.communitiesHasMore = false;
window.communitiesLoading = false;

window.activeCommunity = null;
window.communityComposerImages = [];

function load_composer_communities() {
  const $sel = $('#post-community-select');
  if (!$sel.length) return;
  $.ajax({
    type: 'GET',
    url: '/api/communities?tab=joined&limit=50',
    success: function (res) {
      if (res.result !== 'success') return;
      const list = res.communities || [];
      $sel.find('option:not(:first)').remove();
      list.forEach(c => {
        const prefix = c.visibility === 'private' ? '[Privat] ' : '';
        $sel.append(`<option value="${escapeHtml(c._id)}">${prefix}${escapeHtml(c.name)} (/c/${escapeHtml(c.slug)})</option>`);
      });
    }
  });
}

function auto_fill_community_slug(nameVal) {
  const $slugInput = $('#comm-slug-input');
  if (!$slugInput.length || $slugInput[0].dataset.manual === '1') return;
  const generated = String(nameVal || '')
    .toLowerCase()
    .trim()
    .replace(/[\s_]+/g, '-')
    .replace(/[^a-z0-9-]/g, '')
    .replace(/-{2,}/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 40);
  $slugInput.val(generated);
}

function open_create_community_modal() {
  $('#create-community-error').addClass('hidden').text('');
  $('#create-community-form')[0].reset();
  const $slugInput = $('#comm-slug-input');
  if ($slugInput.length) {
    delete $slugInput[0].dataset.manual;
  }
  $('#create-community-modal').removeClass('hidden');
}

function close_create_community_modal() {
  $('#create-community-modal').addClass('hidden');
}

function submit_create_community(e) {
  if (e) e.preventDefault();
  const $err = $('#create-community-error');
  $err.addClass('hidden').text('');

  const name = ($('#comm-name-input').val() || '').trim();
  const slug = ($('#comm-slug-input').val() || '').trim().toLowerCase();
  const description = ($('#comm-desc-input').val() || '').trim();
  const visibility = $('input[name="comm-visibility"]:checked').val() || 'public';

  const fd = new FormData();
  fd.append('name', name);
  fd.append('slug', slug);
  fd.append('description', description);
  fd.append('visibility', visibility);

  const avatarEl = document.getElementById('comm-avatar-input');
  if (avatarEl && avatarEl.files && avatarEl.files[0]) {
    fd.append('profile_image', avatarEl.files[0]);
  }
  const coverEl = document.getElementById('comm-cover-input');
  if (coverEl && coverEl.files && coverEl.files[0]) {
    fd.append('cover_image', coverEl.files[0]);
  }

  const $btn = $('#comm-create-submit-btn');
  $btn.prop('disabled', true).text('Membuat...');

  $.ajax({
    type: 'POST',
    url: '/api/communities',
    data: fd,
    contentType: false,
    processData: false,
    success: function (res) {
      $btn.prop('disabled', false).text('Buat Komunitas');
      if (res.result === 'success' && res.community) {
        close_create_community_modal();
        window.location.href = `/communities/${encodeURIComponent(res.community.slug)}`;
      } else {
        $err.removeClass('hidden').text(res.msg || 'Gagal membuat komunitas.');
      }
    },
    error: function (xhr) {
      $btn.prop('disabled', false).text('Buat Komunitas');
      const msg = (xhr.responseJSON && xhr.responseJSON.msg) ? xhr.responseJSON.msg : 'Gagal membuat komunitas.';
      $err.removeClass('hidden').text(msg);
    }
  });
}

function switch_communities_tab(tab) {
  window.currentCommunityTab = tab;
  $('.comm-tab').removeClass('text-primary font-bold border-primary-container').addClass('text-on-surface-variant border-transparent');
  $(`#ctab-${tab}`).removeClass('text-on-surface-variant border-transparent').addClass('text-primary font-bold border-primary-container');
  load_communities(tab, '');
}

function load_communities(tab, cursor) {
  tab = tab || window.currentCommunityTab || 'all';
  if (window.communitiesLoading) return;
  window.communitiesLoading = true;

  const q = ($('#communities-search-input').val() || '').trim();
  const isPagination = Boolean(cursor);
  if (!isPagination) {
    window.communitiesNextCursor = null;
    window.communitiesHasMore = false;
    $('#communities-list').html('<div class="text-center text-on-surface-variant py-8 font-body-sm"><i class="fa fa-spinner fa-spin text-xl text-primary mr-2"></i> Memuat komunitas...</div>');
  }

  $.ajax({
    type: 'GET',
    url: `/api/communities?tab=${encodeURIComponent(tab)}&q=${encodeURIComponent(q)}&limit=15${cursor ? `&cursor=${encodeURIComponent(cursor)}` : ''}`,
    success: function (res) {
      window.communitiesLoading = false;
      if (res.result !== 'success') return;

      const list = res.communities || [];
      window.communitiesHasMore = Boolean(res.has_more);
      window.communitiesNextCursor = res.next_cursor || null;

      if (!isPagination) {
        $('#communities-list').empty();
      }
      if (!isPagination && list.length === 0) {
        $('#communities-list').html(`
          <div class="bg-surface-container-lowest rounded-xl p-8 text-center shadow-sm">
            <span class="material-symbols-outlined text-[40px] text-outline mb-2">groups</span>
            <p class="font-label-md text-label-md text-on-surface mb-1">Belum ada komunitas ditemukan</p>
            <p class="font-body-sm text-body-sm text-on-surface-variant mb-4">Coba kata kunci lain atau buat Community / Circle pertama Anda.</p>
            <button type="button" onclick="open_create_community_modal()" class="px-5 py-2 rounded-full bg-primary-container text-on-primary font-label-md text-label-md border-0 cursor-pointer">Buat Circle</button>
          </div>
        `);
      } else {
        list.forEach(c => $('#communities-list').append(render_community_card(c)));
      }

      if (window.communitiesHasMore && window.communitiesNextCursor) {
        $('#communities-load-more-wrap').removeClass('hidden');
      } else {
        $('#communities-load-more-wrap').addClass('hidden');
      }
    },
    error: function (xhr) {
      window.communitiesLoading = false;
      handle_ajax_error(xhr, 'Gagal memuat daftar komunitas.');
    }
  });
}

function load_more_communities() {
  if (window.communitiesHasMore && window.communitiesNextCursor) {
    load_communities(window.currentCommunityTab, window.communitiesNextCursor);
  }
}

function _build_community_card_action_btn(c) {
  const slug = encodeURIComponent(c.slug);
  if (c.is_member) {
    if (c.my_role === 'creator') {
      return `<a href="/communities/${slug}" class="px-3.5 py-1.5 rounded-full bg-secondary-container text-on-secondary-container font-label-sm text-label-sm no-underline font-semibold">Kelola</a>`;
    }
    return `<button type="button" onclick="leave_community_from_list('${slug}')" class="px-3.5 py-1.5 rounded-full bg-surface-container hover:bg-error-container hover:text-error text-on-surface font-label-sm text-label-sm border border-outline-variant/40 cursor-pointer">Keluar</button>`;
  }
  if (c.my_request_status === 'pending_invite') {
    return `<button type="button" onclick="accept_invite_from_list('${slug}')" class="px-3.5 py-1.5 rounded-full bg-primary-container text-on-primary font-label-sm text-label-sm border-0 cursor-pointer hover:bg-primary">Terima Undangan</button>`;
  }
  if (c.my_request_status === 'pending_request') {
    return `<span class="px-3 py-1 rounded-full bg-surface-container text-on-surface-variant font-caption text-caption font-semibold">Menunggu Persetujuan</span>`;
  }
  if (c.visibility === 'private') {
    return `<button type="button" onclick="request_community_from_list('${slug}')" class="px-3.5 py-1.5 rounded-full bg-surface-container-high hover:bg-primary-container hover:text-on-primary text-on-surface font-label-sm text-label-sm border-0 cursor-pointer">Minta Gabung</button>`;
  }
  return `<button type="button" onclick="join_community_from_list('${slug}')" class="px-3.5 py-1.5 rounded-full bg-primary-container text-on-primary font-label-sm text-label-sm border-0 cursor-pointer hover:bg-primary">Gabung</button>`;
}

function render_community_card(c) {
  const safeName = escapeHtml(c.name);
  const safeSlug = escapeHtml(c.slug);
  const safeDesc = escapeHtml(c.description || 'Belum ada deskripsi komunitas.');
  const avatarUrl = c.profile_image && c.profile_image.url ? sanitizeCommunityImageUrl(c.profile_image.url) : '';
  const coverUrl = c.cover_image && c.cover_image.url ? sanitizeCommunityImageUrl(c.cover_image.url) : '';
  const visBadge = c.visibility === 'private'
    ? '<span class="inline-flex items-center gap-0.5 px-2 py-0.5 rounded-full bg-amber-100 text-amber-800 text-[10px] font-semibold"><span class="material-symbols-outlined text-[12px]">lock</span>Private</span>'
    : '<span class="inline-flex items-center gap-0.5 px-2 py-0.5 rounded-full bg-secondary-container text-on-secondary-container text-[10px] font-semibold"><span class="material-symbols-outlined text-[12px]">public</span>Public</span>';

  return `
    <article class="bg-surface-container-lowest rounded-xl overflow-hidden shadow-sm hover:shadow-md transition-all" id="comm-card-${escapeHtml(c._id)}">
      <div class="h-16 w-full bg-gradient-to-r from-primary-container/80 to-tertiary-container/80 overflow-hidden">
        ${coverUrl ? `<img src="${escapeHtml(coverUrl)}" alt="" class="w-full h-full object-cover"/>` : ''}
      </div>
      <div class="p-space-md -mt-6 flex items-start justify-between gap-3">
        <div class="flex items-start gap-3 min-w-0">
          <a href="/communities/${encodeURIComponent(c.slug)}" class="w-12 h-12 rounded-xl border-2 border-surface-container-lowest bg-secondary-container flex items-center justify-center overflow-hidden shadow shrink-0 no-underline">
            ${avatarUrl ? `<img src="${escapeHtml(avatarUrl)}" alt="${safeName}" class="w-full h-full object-cover"/>` : `<span class="font-headline-sm font-bold text-primary">${safeName.charAt(0).toUpperCase()}</span>`}
          </a>
          <div class="min-w-0 pt-5">
            <div class="flex items-center gap-2 flex-wrap">
              <a href="/communities/${encodeURIComponent(c.slug)}" class="font-label-md text-label-md font-bold text-on-surface hover:underline no-underline truncate">${safeName}</a>
              ${visBadge}
            </div>
            <p class="font-caption text-caption text-on-surface-variant m-0">/c/${safeSlug} · ${c.member_count} anggota</p>
            <p class="font-body-sm text-body-sm text-on-surface-variant mt-1.5 mb-0 line-clamp-2">${safeDesc}</p>
          </div>
        </div>
        <div class="pt-5 shrink-0">
          ${_build_community_card_action_btn(c)}
        </div>
      </div>
    </article>
  `;
}

function join_community_from_list(slug) {
  $.post(`/api/communities/${slug}/join`, function () { load_communities(window.currentCommunityTab); })
    .fail(function (xhr) { handle_ajax_error(xhr, 'Gagal bergabung.'); });
}
function leave_community_from_list(slug) {
  if (!confirm('Keluar dari komunitas ini?')) return;
  $.post(`/api/communities/${slug}/leave`, function () { load_communities(window.currentCommunityTab); })
    .fail(function (xhr) { handle_ajax_error(xhr, 'Gagal keluar dari komunitas.'); });
}
function request_community_from_list(slug) {
  $.post(`/api/communities/${slug}/request`, function () { load_communities(window.currentCommunityTab); })
    .fail(function (xhr) { handle_ajax_error(xhr, 'Gagal mengirim permintaan.'); });
}
function accept_invite_from_list(slug) {
  $.post(`/api/communities/${slug}/invite/accept`, function () { load_communities(window.currentCommunityTab); })
    .fail(function (xhr) { handle_ajax_error(xhr, 'Gagal menerima undangan.'); });
}

// --- Detail Page Controller ---

function init_community_detail_page() {
  const rawEl = document.getElementById('initial-community-data');
  if (!rawEl) return;
  try {
    window.activeCommunity = JSON.parse(rawEl.textContent || '{}');
  } catch (e) {
    return;
  }
  window.activeModSubtab = 'reports';
  render_community_actions();
  update_community_detail_access_ui();
  load_community_posts();
}

function render_community_actions() {
  const c = window.activeCommunity;
  if (!c) return;
  const $box = $('#comm-action-controls');
  let html = '';

  if (c.is_banned) {
    html += `<span class="px-3 py-1 rounded-full bg-error-container text-on-error-container font-caption text-caption font-semibold">Banned</span>`;
  } else if (c.is_member) {
    if (c.is_owner || c.my_role === 'creator' || c.my_role === 'owner') {
      html += `<span class="px-3 py-1 rounded-full bg-primary-container text-on-primary font-caption text-caption font-semibold">Owner</span>`;
      html += `<button type="button" onclick="$('#edit-community-modal').removeClass('hidden')" class="px-4 py-1.5 rounded-full bg-surface-container hover:bg-surface-container-high text-on-surface font-label-sm text-label-sm border-0 cursor-pointer inline-flex items-center gap-1"><span class="material-symbols-outlined text-[15px]">settings</span><span>Community Settings</span></button>`;
      html += `<button type="button" onclick="switch_community_detail_tab('moderation')" class="px-3.5 py-1.5 rounded-full bg-secondary-container hover:bg-secondary-container/80 text-on-secondary-container font-label-sm text-label-sm border-0 cursor-pointer inline-flex items-center gap-1"><span class="material-symbols-outlined text-[15px]">shield</span><span>Moderator Tools</span></button>`;
      html += `<button type="button" onclick="delete_community()" class="px-3.5 py-1.5 rounded-full bg-error-container hover:bg-error hover:text-on-error text-on-error-container font-label-sm text-label-sm border-0 cursor-pointer">Hapus</button>`;
    } else {
      if (c.my_role === 'moderator') {
        html += `<span class="px-3 py-1 rounded-full bg-secondary-container text-on-secondary-container font-caption text-caption font-semibold">Moderator</span>`;
        html += `<button type="button" onclick="switch_community_detail_tab('moderation')" class="px-3.5 py-1.5 rounded-full bg-secondary-container hover:bg-secondary-container/80 text-on-secondary-container font-label-sm text-label-sm border-0 cursor-pointer inline-flex items-center gap-1"><span class="material-symbols-outlined text-[15px]">shield</span><span>Moderator Tools</span></button>`;
      }
      html += `<button type="button" onclick="leave_active_community()" class="px-4 py-1.5 rounded-full bg-surface-container hover:bg-error-container hover:text-error text-on-surface font-label-sm text-label-sm border border-outline-variant/50 cursor-pointer">Keluar</button>`;
    }
  } else if (c.my_request_status === 'pending_invite') {
    html += `<button type="button" onclick="accept_active_invite()" class="px-4 py-1.5 rounded-full bg-primary-container text-on-primary font-label-sm text-label-sm border-0 cursor-pointer hover:bg-primary">Terima Undangan</button>`;
    html += `<button type="button" onclick="decline_active_invite()" class="px-3.5 py-1.5 rounded-full bg-surface-container text-on-surface-variant font-label-sm text-label-sm border-0 cursor-pointer">Tolak</button>`;
  } else if (c.my_request_status === 'pending_request') {
    html += `<span class="px-3 py-1 rounded-full bg-surface-container text-on-surface-variant font-caption text-caption font-semibold">Menunggu Persetujuan</span>`;
    html += `<button type="button" onclick="cancel_active_request()" class="px-3.5 py-1.5 rounded-full bg-surface-container hover:bg-error-container hover:text-error text-on-surface font-label-sm text-label-sm border-0 cursor-pointer">Batalkan</button>`;
  } else if (c.visibility === 'private') {
    html += `<button type="button" onclick="request_active_community()" class="px-4 py-1.5 rounded-full bg-primary-container text-on-primary font-label-sm text-label-sm border-0 cursor-pointer hover:bg-primary">Minta Bergabung</button>`;
  } else {
    html += `<button type="button" onclick="join_active_community()" class="px-4 py-1.5 rounded-full bg-primary-container text-on-primary font-label-sm text-label-sm border-0 cursor-pointer hover:bg-primary">Gabung Komunitas</button>`;
  }

  $box.html(html);
  $('#comm-member-count').text(c.member_count);
}

function update_community_detail_access_ui() {
  const c = window.activeCommunity;
  if (!c) return;
  if (c.is_banned) {
    $('#comm-banned-banner').removeClass('hidden');
  } else {
    $('#comm-banned-banner').addClass('hidden');
  }
  if (c.is_member && !c.is_banned) {
    $('#community-post-composer').removeClass('hidden');
  } else {
    $('#community-post-composer').addClass('hidden');
  }
  if (c.can_manage) {
    $('#cdtab-requests').removeClass('hidden');
    $('#cdtab-moderation').removeClass('hidden');
    const pendingCnt = Number(c.pending_reports_count || 0);
    if (pendingCnt > 0) {
      $('#cdtab-mod-badge').text(pendingCnt).removeClass('hidden');
    } else {
      $('#cdtab-mod-badge').addClass('hidden');
    }
  } else {
    $('#cdtab-requests').addClass('hidden');
    $('#cdtab-moderation').addClass('hidden');
  }
  if (c.is_owner || c.my_role === 'creator' || c.my_role === 'owner') {
    $('#comm-add-rule-btn').removeClass('hidden');
  } else {
    $('#comm-add-rule-btn').addClass('hidden');
  }
  render_community_rules_views();
}

function _apply_updated_active_community(comm) {
  if (!comm) return;
  window.activeCommunity = comm;
  $('#comm-title').text(comm.name);
  $('#comm-desc-label').text(comm.description || 'Belum ada deskripsi komunitas.');
  $('#comm-member-count').text(comm.member_count);
  if (comm.profile_image && comm.profile_image.url) {
    if ($('#comm-avatar-img').length) {
      $('#comm-avatar-img').attr('src', sanitizeCommunityImageUrl(comm.profile_image.url));
    }
  }
  if (comm.cover_image && comm.cover_image.url) {
    $('#comm-cover-img').attr('src', sanitizeCommunityImageUrl(comm.cover_image.url)).removeClass('hidden');
  }
  render_community_actions();
  update_community_detail_access_ui();
  load_community_posts();
}

function join_active_community() {
  $.post(`/api/communities/${encodeURIComponent(window.activeCommunity.slug)}/join`, function (res) {
    if (res.result === 'success') _apply_updated_active_community(res.community);
  }).fail(function (xhr) { handle_ajax_error(xhr, 'Gagal bergabung.'); });
}

function leave_active_community() {
  if (!confirm('Apakah Anda yakin ingin keluar dari komunitas ini?')) return;
  $.post(`/api/communities/${encodeURIComponent(window.activeCommunity.slug)}/leave`, function (res) {
    if (res.result === 'success') _apply_updated_active_community(res.community);
  }).fail(function (xhr) { handle_ajax_error(xhr, 'Gagal keluar dari komunitas.'); });
}

function request_active_community() {
  $.post(`/api/communities/${encodeURIComponent(window.activeCommunity.slug)}/request`, function (res) {
    if (res.result === 'success') _apply_updated_active_community(res.community);
  }).fail(function (xhr) { handle_ajax_error(xhr, 'Gagal mengirim permintaan.'); });
}

function cancel_active_request() {
  $.post(`/api/communities/${encodeURIComponent(window.activeCommunity.slug)}/request/cancel`, function (res) {
    if (res.result === 'success') _apply_updated_active_community(res.community);
  }).fail(function (xhr) { handle_ajax_error(xhr, 'Gagal membatalkan permintaan.'); });
}

function accept_active_invite() {
  $.post(`/api/communities/${encodeURIComponent(window.activeCommunity.slug)}/invite/accept`, function (res) {
    if (res.result === 'success') _apply_updated_active_community(res.community);
  }).fail(function (xhr) { handle_ajax_error(xhr, 'Gagal menerima undangan.'); });
}

function decline_active_invite() {
  $.post(`/api/communities/${encodeURIComponent(window.activeCommunity.slug)}/invite/decline`, function (res) {
    if (res.result === 'success') _apply_updated_active_community(res.community);
  }).fail(function (xhr) { handle_ajax_error(xhr, 'Gagal menolak undangan.'); });
}

function switch_community_detail_tab(tab) {
  $('.comm-dtab').removeClass('text-primary font-bold border-primary-container').addClass('text-on-surface-variant border-transparent');
  $(`#cdtab-${tab}`).removeClass('text-on-surface-variant border-transparent').addClass('text-primary font-bold border-primary-container');
  $('#comm-panel-posts, #comm-panel-members, #comm-panel-rules, #comm-panel-requests, #comm-panel-moderation').addClass('hidden');
  $(`#comm-panel-${tab}`).removeClass('hidden');

  if (tab === 'posts') load_community_posts();
  else if (tab === 'members') load_community_members();
  else if (tab === 'rules') render_community_rules_views();
  else if (tab === 'requests') load_community_requests();
  else if (tab === 'moderation') switch_community_mod_subtab(window.activeModSubtab || 'reports');
}

function load_community_posts() {
  const c = window.activeCommunity;
  if (!c) return;
  if (c.visibility === 'private' && !c.is_member) {
    $('#community-posts-box').html(`
      <div class="bg-surface-container-lowest rounded-xl p-8 text-center shadow-sm">
        <span class="material-symbols-outlined text-[40px] text-amber-700 mb-2">lock</span>
        <p class="font-label-md text-label-md text-on-surface mb-1">Komunitas Privat</p>
        <p class="font-body-sm text-body-sm text-on-surface-variant m-0">Bergabunglah melalui permintaan keanggotaan atau undangan pengelola untuk melihat dan menulis postingan.</p>
      </div>
    `);
    return;
  }

  $.ajax({
    type: 'GET',
    url: `/api/communities/${encodeURIComponent(c.slug)}/posts`,
    success: function (res) {
      if (res.result !== 'success') return;
      const posts = res.posts || [];
      if (posts.length === 0) {
        $('#community-posts-box').html('<div class="bg-surface-container-lowest rounded-xl p-8 text-center text-on-surface-variant font-body-sm shadow-sm">Belum ada postingan di komunitas ini.</div>');
        return;
      }
      let html = '';
      posts.forEach(p => { html += render_post_card(p, true); });
      $('#community-posts-box').html(html);
    },
    error: function (xhr) {
      if (xhr.status === 403) {
        $('#community-posts-box').html('<div class="bg-surface-container-lowest rounded-xl p-8 text-center text-on-surface-variant font-body-sm shadow-sm">Hanya anggota yang dapat melihat postingan komunitas privat ini.</div>');
      } else {
        handle_ajax_error(xhr, 'Gagal memuat postingan komunitas.');
      }
    }
  });
}

function load_community_members() {
  const c = window.activeCommunity;
  if (!c) return;
  if (c.visibility === 'private' && !c.is_member) {
    $('#community-members-box').html('<div class="bg-surface-container-lowest rounded-xl p-6 text-center text-on-surface-variant font-body-sm shadow-sm">Daftar anggota disembunyikan untuk non-anggota komunitas privat.</div>');
    return;
  }
  $.ajax({
    type: 'GET',
    url: `/api/communities/${encodeURIComponent(c.slug)}/members`,
    success: function (res) {
      if (res.result !== 'success') return;
      const members = res.members || [];
      let html = '';
      members.forEach(m => {
        const avatar = sanitizeAvatarUrl(m.profile_pic_real);
        const isRowOwner = (m.role === 'creator' || m.role === 'owner' || m.username === c.creator_id);
        const isRowMod = (m.role === 'moderator');
        const roleBadge = isRowOwner
          ? '<span class="px-2 py-0.5 rounded-full bg-primary-container text-on-primary text-[10px] font-semibold">Owner</span>'
          : (isRowMod
            ? '<span class="px-2 py-0.5 rounded-full bg-secondary-container text-on-secondary-container text-[10px] font-semibold">Moderator</span>'
            : '<span class="px-2 py-0.5 rounded-full bg-surface-container text-on-surface-variant text-[10px] font-medium">Member</span>');
        let manageBtns = '';
        const viewerIsOwner = Boolean(c.is_owner || c.my_role === 'creator' || c.my_role === 'owner');
        if (c.can_manage && !isRowOwner) {
          if (viewerIsOwner) {
            const nextRole = isRowMod ? 'member' : 'moderator';
            const roleLabel = isRowMod ? 'Jadikan Member' : 'Jadikan Moderator';
            manageBtns += `<button type="button" onclick="update_community_member_role('${escapeHtml(m.username)}', '${nextRole}')" class="px-2.5 py-1 rounded-full bg-surface-container hover:bg-surface-container-high text-on-surface text-caption border-0 cursor-pointer">${roleLabel}</button>`;
          }
          if (viewerIsOwner || !isRowMod) {
            manageBtns += `<button type="button" onclick="remove_community_member('${escapeHtml(m.username)}')" class="px-2.5 py-1 rounded-full bg-surface-container hover:bg-error-container hover:text-error text-on-surface text-caption border-0 cursor-pointer">Keluarkan</button>`;
            manageBtns += `<button type="button" onclick="confirm_ban_community_member('${escapeHtml(m.username)}')" class="px-2.5 py-1 rounded-full bg-error-container hover:bg-error hover:text-on-error text-on-error-container text-caption border-0 cursor-pointer">Ban</button>`;
          }
        }
        html += `
          <div class="bg-surface-container-lowest rounded-xl p-space-md shadow-sm flex items-center justify-between gap-3">
            <a href="/user/${encodeURIComponent(m.username)}" class="flex items-center gap-3 min-w-0 no-underline text-inherit">
              <img src="${avatar}" alt="${escapeHtml(m.profile_name)}" class="w-10 h-10 rounded-full object-cover shrink-0"/>
              <div class="min-w-0">
                <div class="flex items-center gap-1.5">
                  <span class="font-label-md text-label-md font-bold text-on-surface truncate">${escapeHtml(m.profile_name)}</span>
                  ${roleBadge}
                </div>
                <span class="font-caption text-caption text-on-surface-variant">@${escapeHtml(m.username)}</span>
              </div>
            </a>
            <div class="flex items-center gap-1.5 shrink-0">${manageBtns}</div>
          </div>
        `;
      });
      $('#community-members-box').html(html || '<div class="text-center text-on-surface-variant py-6 font-body-sm">Belum ada anggota.</div>');
    },
    error: function (xhr) { handle_ajax_error(xhr, 'Gagal memuat daftar anggota.'); }
  });
}

function load_community_requests() {
  const c = window.activeCommunity;
  if (!c || !c.can_manage) return;
  $.ajax({
    type: 'GET',
    url: `/api/communities/${encodeURIComponent(c.slug)}/requests`,
    success: function (res) {
      if (res.result !== 'success') return;
      const items = res.requests || [];
      if (!items.length) {
        $('#community-requests-box').html('<div class="bg-surface-container-lowest rounded-xl p-6 text-center text-on-surface-variant font-body-sm shadow-sm">Tidak ada permintaan atau undangan tertunda.</div>');
        return;
      }
      let html = '';
      items.forEach(r => {
        const avatar = sanitizeAvatarUrl(r.profile_pic_real);
        const typeLabel = r.request_type === 'invite' ? 'Undangan Terkirim' : 'Permintaan Bergabung';
        const actions = r.request_type === 'request'
          ? `<button type="button" onclick="approve_community_request('${escapeHtml(r.user_id)}')" class="px-3 py-1 rounded-full bg-primary-container text-on-primary text-caption font-semibold border-0 cursor-pointer">Setujui</button>
             <button type="button" onclick="reject_community_request('${escapeHtml(r.user_id)}')" class="px-3 py-1 rounded-full bg-error-container text-on-error-container text-caption font-semibold border-0 cursor-pointer">Tolak</button>`
          : `<button type="button" onclick="reject_community_request('${escapeHtml(r.user_id)}')" class="px-3 py-1 rounded-full bg-surface-container text-on-surface-variant text-caption border-0 cursor-pointer">Batalkan</button>`;
        html += `
          <div class="bg-surface-container-lowest rounded-xl p-space-md shadow-sm flex items-center justify-between gap-3">
            <div class="flex items-center gap-3 min-w-0">
              <img src="${avatar}" alt="" class="w-10 h-10 rounded-full object-cover shrink-0"/>
              <div class="min-w-0">
                <div class="font-label-md text-label-md font-bold text-on-surface truncate">${escapeHtml(r.profile_name)} <span class="font-normal text-on-surface-variant">@${escapeHtml(r.user_id)}</span></div>
                <div class="font-caption text-caption text-on-surface-variant">${typeLabel}</div>
              </div>
            </div>
            <div class="flex items-center gap-1.5 shrink-0">${actions}</div>
          </div>
        `;
      });
      $('#community-requests-box').html(html);
    },
    error: function (xhr) { handle_ajax_error(xhr, 'Gagal memuat permintaan keanggotaan.'); }
  });
}

function submit_invite_member(e) {
  if (e) e.preventDefault();
  const uname = ($('#comm-invite-username').val() || '').trim().replace(/^@/, '');
  if (!uname) return;
  $.ajax({
    type: 'POST',
    url: `/api/communities/${encodeURIComponent(window.activeCommunity.slug)}/invite`,
    contentType: 'application/json',
    data: JSON.stringify({ username: uname }),
    success: function (res) {
      $('#comm-invite-username').val('');
      alert(res.msg || 'Undangan terkirim.');
      load_community_requests();
    },
    error: function (xhr) { handle_ajax_error(xhr, 'Gagal mengundang pengguna.'); }
  });
}

function approve_community_request(targetUsername) {
  $.post(`/api/communities/${encodeURIComponent(window.activeCommunity.slug)}/requests/${encodeURIComponent(targetUsername)}/approve`, function (res) {
    if (res.community) _apply_updated_active_community(res.community);
    load_community_requests();
  }).fail(function (xhr) { handle_ajax_error(xhr, 'Gagal menyetujui.'); });
}

function reject_community_request(targetUsername) {
  $.post(`/api/communities/${encodeURIComponent(window.activeCommunity.slug)}/requests/${encodeURIComponent(targetUsername)}/reject`, function () {
    load_community_requests();
  }).fail(function (xhr) { handle_ajax_error(xhr, 'Gagal menolak.'); });
}

function open_mod_confirm_modal(opts) {
  if (!$('#comm-mod-confirm-modal').length) {
    if (confirm(opts.message || 'Konfirmasi tindakan moderasi?')) {
      const reason = opts.askReason ? (prompt('Alasan tindakan (opsional):') || '') : '';
      if (typeof opts.onConfirm === 'function') opts.onConfirm(reason);
    }
    return;
  }
  $('#mod-confirm-title').text(opts.title || 'Konfirmasi Tindakan Moderasi');
  $('#mod-confirm-message').text(opts.message || 'Apakah Anda yakin melanjutkan tindakan ini?');
  $('#mod-confirm-reason').val('');
  if (opts.askReason) {
    $('#mod-confirm-reason-wrap').removeClass('hidden');
  } else {
    $('#mod-confirm-reason-wrap').addClass('hidden');
  }
  const $btn = $('#mod-confirm-submit-btn');
  $btn.text(opts.confirmLabel || 'Konfirmasi');
  $btn.off('click').on('click', function () {
    const reason = ($('#mod-confirm-reason').val() || '').trim();
    close_mod_confirm_modal();
    if (typeof opts.onConfirm === 'function') opts.onConfirm(reason);
  });
  $('#comm-mod-confirm-modal').removeClass('hidden');
}

function close_mod_confirm_modal() {
  $('#comm-mod-confirm-modal').addClass('hidden');
}

function remove_community_member(targetUsername) {
  open_mod_confirm_modal({
    title: 'Keluarkan Anggota',
    message: `Apakah Anda yakin ingin mengeluarkan @${targetUsername} dari komunitas? Pengguna masih dapat bergabung kembali jika tidak di-ban.`,
    askReason: true,
    confirmLabel: 'Keluarkan',
    onConfirm: function (reason) {
      $.ajax({
        type: 'POST',
        url: `/api/communities/${encodeURIComponent(window.activeCommunity.slug)}/members/${encodeURIComponent(targetUsername)}/remove`,
        contentType: 'application/json',
        data: JSON.stringify({ reason: reason }),
        success: function (res) {
          if (res.community) _apply_updated_active_community(res.community);
          load_community_members();
        },
        error: function (xhr) { handle_ajax_error(xhr, 'Gagal mengeluarkan anggota.'); }
      });
    }
  });
}

function confirm_ban_community_member(targetUsername) {
  open_mod_confirm_modal({
    title: 'Ban Anggota Komunitas',
    message: `Blokir (Ban) @${targetUsername} dari komunitas? Pengguna ini akan dikeluarkan dan tidak dapat bergabung kembali atau berinteraksi di komunitas.`,
    askReason: true,
    confirmLabel: 'Ban Pengguna',
    onConfirm: function (reason) {
      $.ajax({
        type: 'POST',
        url: `/api/communities/${encodeURIComponent(window.activeCommunity.slug)}/members/${encodeURIComponent(targetUsername)}/ban`,
        contentType: 'application/json',
        data: JSON.stringify({ reason: reason }),
        success: function (res) {
          if (res.community) _apply_updated_active_community(res.community);
          load_community_members();
          if (window.activeModSubtab === 'bans') load_community_bans();
        },
        error: function (xhr) { handle_ajax_error(xhr, 'Gagal mem-ban anggota.'); }
      });
    }
  });
}

function confirm_unban_community_member(targetUsername) {
  open_mod_confirm_modal({
    title: 'Cabut Ban Pengguna',
    message: `Cabut status ban untuk @${targetUsername}? Mereka tidak otomatis menjadi anggota kembali.`,
    askReason: false,
    confirmLabel: 'Cabut Ban',
    onConfirm: function () {
      $.post(`/api/communities/${encodeURIComponent(window.activeCommunity.slug)}/members/${encodeURIComponent(targetUsername)}/unban`, function () {
        load_community_bans();
      }).fail(function (xhr) { handle_ajax_error(xhr, 'Gagal mencabut ban.'); });
    }
  });
}

function update_community_member_role(targetUsername, role) {
  const roleLabel = role === 'moderator' ? 'Moderator' : 'Member';
  open_mod_confirm_modal({
    title: 'Ubah Peran Anggota',
    message: `Ubah peran @${targetUsername} menjadi ${roleLabel}?`,
    askReason: false,
    confirmLabel: `Jadikan ${roleLabel}`,
    onConfirm: function () {
      $.ajax({
        type: 'POST',
        url: `/api/communities/${encodeURIComponent(window.activeCommunity.slug)}/members/${encodeURIComponent(targetUsername)}/role`,
        contentType: 'application/json',
        data: JSON.stringify({ role: role }),
        success: function () { load_community_members(); },
        error: function (xhr) { handle_ajax_error(xhr, 'Gagal mengubah peran.'); }
      });
    }
  });
}

function toggle_community_pin_post(commId, postId, currentlyPinned) {
  const action = currentlyPinned ? 'unpin' : 'pin';
  const idRef = window.activeCommunity ? window.activeCommunity.slug : commId;
  $.post(`/api/communities/${encodeURIComponent(idRef)}/posts/${encodeURIComponent(postId)}/${action}`, function () {
    if (window.activeCommunity && typeof load_community_posts === 'function') {
      load_community_posts();
    } else {
      window.location.reload();
    }
  }).fail(function (xhr) { handle_ajax_error(xhr, 'Gagal mengubah status pin postingan.'); });
}

function confirm_mod_delete_post(commId, postId) {
  const idRef = window.activeCommunity ? window.activeCommunity.slug : commId;
  open_mod_confirm_modal({
    title: 'Hapus Postingan (Moderasi)',
    message: 'Hapus postingan ini dari komunitas? Tindakan ini tidak dapat dibatalkan.',
    askReason: true,
    confirmLabel: 'Hapus Post',
    onConfirm: function (reason) {
      $.ajax({
        type: 'POST',
        url: `/api/communities/${encodeURIComponent(idRef)}/posts/${encodeURIComponent(postId)}/delete`,
        contentType: 'application/json',
        data: JSON.stringify({ reason: reason }),
        success: function () {
          $(`#${postId}`).fadeOut(200, function () { $(this).remove(); });
        },
        error: function (xhr) { handle_ajax_error(xhr, 'Gagal menghapus postingan.'); }
      });
    }
  });
}

function confirm_mod_delete_comment(postId, commentId) {
  const $postEl = $(`#${postId}`);
  const commId = (window.activeCommunity && window.activeCommunity._id) || $postEl.attr('data-community-id') || '';
  if (!commId) return;
  open_mod_confirm_modal({
    title: 'Hapus Komentar (Moderasi)',
    message: 'Hapus komentar yang melanggar aturan ini? Balasan terkait akan tetap terjaga struktur thread-nya.',
    askReason: true,
    confirmLabel: 'Hapus Komentar',
    onConfirm: function (reason) {
      $.ajax({
        type: 'POST',
        url: `/api/communities/${encodeURIComponent(commId)}/comments/${encodeURIComponent(commentId)}/delete`,
        contentType: 'application/json',
        data: JSON.stringify({ reason: reason }),
        success: function () {
          if (typeof fetch_comments === 'function') fetch_comments(postId);
        },
        error: function (xhr) { handle_ajax_error(xhr, 'Gagal menghapus komentar.'); }
      });
    }
  });
}

function render_community_rules_views() {
  const c = window.activeCommunity;
  if (!c) return;
  const rules = Array.isArray(c.rules) ? c.rules : [];
  if (rules.length > 0) {
    $('#cdtab-rules-count').text(rules.length).removeClass('hidden');
  } else {
    $('#cdtab-rules-count').addClass('hidden');
  }

  const isOwner = Boolean(c.is_owner || c.my_role === 'creator' || c.my_role === 'owner');
  let tabHtml = '';
  let sideHtml = '';
  let compHtml = '';

  if (rules.length === 0) {
    tabHtml = '<div class="bg-surface-container-lowest rounded-xl p-6 text-center text-on-surface-variant font-body-sm shadow-sm">Belum ada aturan komunitas yang ditetapkan.</div>';
    sideHtml = '<p class="text-on-surface-variant m-0">Belum ada aturan khusus. Tetap patuhi pedoman umum Sweeter.</p>';
    compHtml = '<span>Belum ada aturan khusus komunitas.</span>';
  } else {
    rules.forEach((r, idx) => {
      const titleEsc = escapeHtml(r.title || '');
      const descEsc = escapeHtml(r.description || '');
      const ridEsc = escapeHtml(r.id || '');
      let ownerBtns = '';
      if (isOwner) {
        ownerBtns = `
          <div class="flex items-center gap-1.5 shrink-0">
            <button type="button" onclick="open_community_rule_modal('${ridEsc}')" class="px-2.5 py-1 rounded-full bg-surface-container hover:bg-surface-container-high text-on-surface text-caption border-0 cursor-pointer">Edit</button>
            <button type="button" onclick="confirm_delete_community_rule('${ridEsc}')" class="px-2.5 py-1 rounded-full bg-error-container hover:bg-error hover:text-on-error text-on-error-container text-caption border-0 cursor-pointer">Hapus</button>
          </div>
        `;
      }
      tabHtml += `
        <div class="bg-surface-container-lowest rounded-xl p-space-md shadow-sm flex items-start justify-between gap-3">
          <div class="min-w-0">
            <div class="font-label-md text-label-md font-bold text-on-surface">${idx + 1}. ${titleEsc}</div>
            ${descEsc ? `<p class="font-body-sm text-body-sm text-on-surface-variant m-0 mt-1 whitespace-pre-wrap">${descEsc}</p>` : ''}
          </div>
          ${ownerBtns}
        </div>
      `;
      sideHtml += `<div class="leading-snug"><strong class="text-on-surface">${idx + 1}. ${titleEsc}</strong>${descEsc ? `<div class="text-on-surface-variant line-clamp-2">${descEsc}</div>` : ''}</div>`;
      compHtml += `<div><strong>${idx + 1}. ${titleEsc}</strong>${descEsc ? ` — ${descEsc}` : ''}</div>`;
    });
  }

  $('#community-rules-box').html(tabHtml);
  $('#comm-sidebar-rules-list').html(sideHtml);
  $('#comm-composer-rules-list').html(compHtml);
}

function toggle_composer_rules_panel() {
  $('#comm-composer-rules-panel').toggleClass('hidden');
}

function toggle_comment_rules_helper(commId, postId) {
  const $box = $(`#comment-rules-preview-${postId}`);
  if (!$box.hasClass('hidden')) {
    $box.addClass('hidden');
    return;
  }
  const renderRulesInto = function (rules) {
    if (!rules || rules.length === 0) {
      $box.html('<span>Belum ada aturan khusus di komunitas ini.</span>').removeClass('hidden');
      return;
    }
    let h = '<div class="font-bold text-on-surface mb-1">Aturan Komunitas:</div>';
    rules.forEach((r, idx) => {
      h += `<div>${idx + 1}. <strong>${escapeHtml(r.title)}</strong>${r.description ? ` — ${escapeHtml(r.description)}` : ''}</div>`;
    });
    $box.html(h).removeClass('hidden');
  };
  if (window.activeCommunity && String(window.activeCommunity._id) === String(commId)) {
    renderRulesInto(window.activeCommunity.rules || []);
    return;
  }
  $.get(`/api/communities/${encodeURIComponent(commId)}/rules`, function (res) {
    renderRulesInto((res && res.rules) || []);
  }).fail(function () {
    $box.html('<span>Tidak dapat memuat aturan komunitas.</span>').removeClass('hidden');
  });
}

function open_community_rule_modal(ruleId) {
  const c = window.activeCommunity;
  if (!c) return;
  if (ruleId) {
    const rule = (c.rules || []).find(r => r.id === ruleId);
    if (!rule) return;
    $('#comm-rule-modal-title').text('Edit Aturan Komunitas');
    $('#comm-rule-edit-id').val(rule.id);
    $('#comm-rule-title-input').val(rule.title || '');
    $('#comm-rule-desc-input').val(rule.description || '');
  } else {
    $('#comm-rule-modal-title').text('Tambah Aturan Komunitas');
    $('#comm-rule-edit-id').val('');
    $('#comm-rule-title-input').val('');
    $('#comm-rule-desc-input').val('');
  }
  $('#comm-rule-modal').removeClass('hidden');
}

function submit_community_rule_form(e) {
  if (e) e.preventDefault();
  const c = window.activeCommunity;
  if (!c) return;
  const editId = ($('#comm-rule-edit-id').val() || '').trim();
  const title = ($('#comm-rule-title-input').val() || '').trim();
  const description = ($('#comm-rule-desc-input').val() || '').trim();
  const url = editId
    ? `/api/communities/${encodeURIComponent(c.slug)}/rules/${encodeURIComponent(editId)}`
    : `/api/communities/${encodeURIComponent(c.slug)}/rules`;

  $.ajax({
    type: 'POST',
    url: url,
    contentType: 'application/json',
    data: JSON.stringify({ title: title, description: description }),
    success: function (res) {
      $('#comm-rule-modal').addClass('hidden');
      if (res && Array.isArray(res.rules)) {
        window.activeCommunity.rules = res.rules;
        render_community_rules_views();
      }
    },
    error: function (xhr) { handle_ajax_error(xhr, 'Gagal menyimpan aturan.'); }
  });
}

function confirm_delete_community_rule(ruleId) {
  const c = window.activeCommunity;
  if (!c) return;
  open_mod_confirm_modal({
    title: 'Hapus Aturan Komunitas',
    message: 'Hapus aturan ini? Postingan dan komentar yang sudah ada tidak akan dihapus secara otomatis.',
    askReason: false,
    confirmLabel: 'Hapus Aturan',
    onConfirm: function () {
      $.post(`/api/communities/${encodeURIComponent(c.slug)}/rules/${encodeURIComponent(ruleId)}/delete`, function (res) {
        if (res && Array.isArray(res.rules)) {
          window.activeCommunity.rules = res.rules;
          render_community_rules_views();
        }
      }).fail(function (xhr) { handle_ajax_error(xhr, 'Gagal menghapus aturan.'); });
    }
  });
}

function switch_community_mod_subtab(sub) {
  window.activeModSubtab = sub;
  $('.comm-mod-subtab').removeClass('bg-primary-container text-on-primary').addClass('bg-surface-container text-on-surface');
  $(`#modsub-${sub}`).removeClass('bg-surface-container text-on-surface').addClass('bg-primary-container text-on-primary');
  $('#comm-mod-reports-box, #comm-mod-bans-box, #comm-mod-logs-box').addClass('hidden');
  $('#mod-report-status-filter-wrap').addClass('hidden');

  if (sub === 'reports') {
    $('#comm-mod-reports-box').removeClass('hidden');
    $('#mod-report-status-filter-wrap').removeClass('hidden');
    load_community_moderation_reports();
  } else if (sub === 'bans') {
    $('#comm-mod-bans-box').removeClass('hidden');
    load_community_bans();
  } else if (sub === 'logs') {
    $('#comm-mod-logs-box').removeClass('hidden');
    load_community_moderation_logs();
  }
}

function load_community_moderation_reports() {
  const c = window.activeCommunity;
  if (!c || !c.can_manage) return;
  const statusFilter = $('#mod-report-status-filter').val() || 'pending';
  $.ajax({
    type: 'GET',
    url: `/api/communities/${encodeURIComponent(c.slug)}/moderation/reports?status=${encodeURIComponent(statusFilter)}`,
    success: function (res) {
      if (res.result !== 'success') return;
      const reports = res.reports || [];
      if (res.counts && typeof res.counts.pending === 'number') {
        window.activeCommunity.pending_reports_count = res.counts.pending;
        if (res.counts.pending > 0) $('#cdtab-mod-badge').text(res.counts.pending).removeClass('hidden');
        else $('#cdtab-mod-badge').addClass('hidden');
      }
      if (reports.length === 0) {
        $('#comm-mod-reports-box').html('<div class="bg-surface-container-lowest rounded-xl p-6 text-center text-on-surface-variant font-body-sm shadow-sm">Tidak ada laporan dalam kategori ini.</div>');
        return;
      }
      let html = '';
      reports.forEach(r => {
        const snap = r.target_snapshot || {};
        const excerpt = snap.comment || snap.content || '';
        const dispStatus = r.community_status || r.status || 'pending';
        const notesHtml = (r.moderation_notes || []).map(n => `
          <div class="text-xs bg-surface-container-low rounded-lg px-2.5 py-1.5 text-on-surface-variant">
            <strong>@${escapeHtml(n.author)}</strong> (${escapeHtml(n.role || 'mod')}): ${escapeHtml(n.note || '')}
          </div>
        `).join('');
        html += `
          <div class="bg-surface-container-lowest rounded-xl p-space-md shadow-sm flex flex-col gap-2.5">
            <div class="flex items-start justify-between gap-2 flex-wrap">
              <div>
                <span class="px-2 py-0.5 rounded-full bg-secondary-container text-on-secondary-container text-[11px] font-semibold uppercase">${escapeHtml(r.target_type)}</span>
                <span class="ml-1.5 font-label-sm font-bold text-on-surface">${escapeHtml(r.reason_label || r.reason)}</span>
                <div class="font-caption text-caption text-on-surface-variant mt-0.5">
                  Terlapor: <strong>@${escapeHtml(r.target_author || '-')}</strong> · Pelapor: @${escapeHtml(r.reporter_id || '-')} · ${time2str(new Date(r.created_at))}
                </div>
              </div>
              <span class="px-2.5 py-0.5 rounded-full bg-surface-container text-on-surface text-[11px] font-semibold uppercase">${escapeHtml(dispStatus)}</span>
            </div>
            ${excerpt ? `<div class="p-2.5 rounded-lg bg-surface-container-low text-xs text-on-surface italic">"${escapeHtml(excerpt)}"</div>` : ''}
            ${r.description ? `<p class="text-xs text-on-surface-variant m-0">Detail pelapor: ${escapeHtml(r.description)}</p>` : ''}
            ${notesHtml ? `<div class="flex flex-col gap-1">${notesHtml}</div>` : ''}
            <div class="pt-2 border-t border-surface-container flex flex-col gap-2">
              <div class="grid grid-cols-1 sm:grid-cols-2 gap-2">
                <select id="mod-rep-status-${r._id}" class="px-2.5 py-1.5 rounded-lg bg-surface-container-low border border-outline-variant/40 text-xs">
                  <option value="pending" ${dispStatus === 'pending' ? 'selected' : ''}>Pending</option>
                  <option value="reviewed" ${dispStatus === 'reviewed' ? 'selected' : ''}>Reviewed</option>
                  <option value="resolved" ${dispStatus === 'resolved' ? 'selected' : ''}>Resolved</option>
                  <option value="dismissed" ${dispStatus === 'dismissed' ? 'selected' : ''}>Dismissed</option>
                </select>
                <select id="mod-rep-action-${r._id}" class="px-2.5 py-1.5 rounded-lg bg-surface-container-low border border-outline-variant/40 text-xs">
                  <option value="none">Tanpa Tindakan Tambahan</option>
                  ${r.target_type === 'post' ? '<option value="delete_post">Hapus Postingan</option>' : ''}
                  ${(r.target_type === 'comment' || r.target_type === 'reply') ? '<option value="delete_comment">Hapus Komentar</option>' : ''}
                  <option value="kick_user">Keluarkan Penulis</option>
                  <option value="ban_user">Ban Penulis</option>
                </select>
              </div>
              <div class="flex items-center gap-2">
                <input id="mod-rep-note-${r._id}" type="text" maxlength="500" placeholder="Catatan tindakan moderator..." class="flex-1 px-3 py-1.5 rounded-lg bg-surface-container-low border border-outline-variant/40 text-xs"/>
                <button type="button" onclick="submit_community_report_review('${r._id}')" class="px-3.5 py-1.5 rounded-full bg-primary-container text-on-primary font-label-sm text-xs border-0 cursor-pointer hover:bg-primary">Simpan</button>
              </div>
            </div>
          </div>
        `;
      });
      $('#comm-mod-reports-box').html(html);
    },
    error: function (xhr) { handle_ajax_error(xhr, 'Gagal memuat antrean laporan.'); }
  });
}

function submit_community_report_review(reportId) {
  const c = window.activeCommunity;
  if (!c) return;
  const statusVal = $(`#mod-rep-status-${reportId}`).val();
  const actionVal = $(`#mod-rep-action-${reportId}`).val() || 'none';
  const noteVal = ($(`#mod-rep-note-${reportId}`).val() || '').trim();
  const sendUpdate = function () {
    $.ajax({
      type: 'POST',
      url: `/api/communities/${encodeURIComponent(c.slug)}/moderation/reports/${encodeURIComponent(reportId)}`,
      contentType: 'application/json',
      data: JSON.stringify({ status: statusVal, action: actionVal, note: noteVal }),
      success: function () {
        load_community_moderation_reports();
      },
      error: function (xhr) { handle_ajax_error(xhr, 'Gagal memperbarui laporan.'); }
    });
  };
  if (actionVal !== 'none') {
    open_mod_confirm_modal({
      title: 'Konfirmasi Tindakan Laporan',
      message: `Jalankan tindakan "${actionVal}" sekaligus memperbarui status laporan menjadi "${statusVal}"?`,
      askReason: false,
      confirmLabel: 'Jalankan',
      onConfirm: sendUpdate
    });
  } else {
    sendUpdate();
  }
}

function load_community_bans() {
  const c = window.activeCommunity;
  if (!c || !c.can_manage) return;
  $.ajax({
    type: 'GET',
    url: `/api/communities/${encodeURIComponent(c.slug)}/bans`,
    success: function (res) {
      if (res.result !== 'success') return;
      const bans = res.bans || [];
      if (bans.length === 0) {
        $('#comm-mod-bans-box').html('<div class="bg-surface-container-lowest rounded-xl p-6 text-center text-on-surface-variant font-body-sm shadow-sm">Tidak ada pengguna yang sedang di-ban.</div>');
        return;
      }
      let html = '';
      bans.forEach(b => {
        const avatar = sanitizeAvatarUrl(b.profile_pic_real);
        html += `
          <div class="bg-surface-container-lowest rounded-xl p-space-md shadow-sm flex items-center justify-between gap-3">
            <div class="flex items-center gap-3 min-w-0">
              <img src="${avatar}" alt="${escapeHtml(b.profile_name)}" class="w-10 h-10 rounded-full object-cover shrink-0"/>
              <div class="min-w-0">
                <div class="font-label-md font-bold text-on-surface truncate">${escapeHtml(b.profile_name)} (@${escapeHtml(b.user_id)})</div>
                <div class="font-caption text-caption text-on-surface-variant">Di-ban oleh @${escapeHtml(b.banned_by)} · ${b.reason ? 'Alasan: ' + escapeHtml(b.reason) : 'Tanpa alasan'}</div>
              </div>
            </div>
            <button type="button" onclick="confirm_unban_community_member('${escapeHtml(b.user_id)}')" class="px-3 py-1.5 rounded-full bg-surface-container hover:bg-surface-container-high text-on-surface text-caption border-0 cursor-pointer shrink-0">Cabut Ban</button>
          </div>
        `;
      });
      $('#comm-mod-bans-box').html(html);
    },
    error: function (xhr) { handle_ajax_error(xhr, 'Gagal memuat daftar ban.'); }
  });
}

function load_community_moderation_logs() {
  const c = window.activeCommunity;
  if (!c || !c.can_manage) return;
  $.ajax({
    type: 'GET',
    url: `/api/communities/${encodeURIComponent(c.slug)}/moderation/logs`,
    success: function (res) {
      if (res.result !== 'success') return;
      const logs = res.logs || [];
      if (logs.length === 0) {
        $('#comm-mod-logs-box').html('<div class="bg-surface-container-lowest rounded-xl p-6 text-center text-on-surface-variant font-body-sm shadow-sm">Belum ada riwayat tindakan moderasi.</div>');
        return;
      }
      let html = '';
      logs.forEach(l => {
        html += `
          <div class="bg-surface-container-lowest rounded-xl p-space-md shadow-sm flex flex-col gap-1">
            <div class="flex items-center justify-between gap-2">
              <span class="px-2 py-0.5 rounded-full bg-surface-container text-on-surface text-[11px] font-semibold">${escapeHtml(l.action_type)}</span>
              <span class="font-caption text-caption text-on-surface-variant">${time2str(new Date(l.created_at))}</span>
            </div>
            <div class="text-xs text-on-surface">
              <strong>@${escapeHtml(l.actor_username)}</strong>
              ${l.target_user ? ` → @${escapeHtml(l.target_user)}` : ''}
              ${l.target_type ? ` (${escapeHtml(l.target_type)})` : ''}
            </div>
            ${l.reason ? `<div class="text-xs text-on-surface-variant italic">Alasan: ${escapeHtml(l.reason)}</div>` : ''}
          </div>
        `;
      });
      $('#comm-mod-logs-box').html(html);
    },
    error: function (xhr) { handle_ajax_error(xhr, 'Gagal memuat riwayat moderasi.'); }
  });
}

function submit_edit_community(e) {
  if (e) e.preventDefault();
  const fd = new FormData();
  fd.append('name', ($('#edit-comm-name').val() || '').trim());
  fd.append('description', ($('#edit-comm-desc').val() || '').trim());
  fd.append('visibility', $('#edit-comm-visibility').val() || 'public');
  const av = document.getElementById('edit-comm-avatar');
  if (av && av.files && av.files[0]) fd.append('profile_image', av.files[0]);
  const cv = document.getElementById('edit-comm-cover');
  if (cv && cv.files && cv.files[0]) fd.append('cover_image', cv.files[0]);

  $.ajax({
    type: 'POST',
    url: `/api/communities/${encodeURIComponent(window.activeCommunity.slug)}/update`,
    data: fd,
    contentType: false,
    processData: false,
    success: function (res) {
      $('#edit-community-modal').addClass('hidden');
      if (res.community) _apply_updated_active_community(res.community);
    },
    error: function (xhr) { handle_ajax_error(xhr, 'Gagal memperbarui komunitas.'); }
  });
}

function delete_community() {
  if (!confirm('Hapus permanen komunitas ini beserta seluruh postingan di dalamnya?')) return;
  $.ajax({
    type: 'DELETE',
    url: `/api/communities/${encodeURIComponent(window.activeCommunity.slug)}`,
    success: function () {
      window.location.href = '/communities';
    },
    error: function (xhr) { handle_ajax_error(xhr, 'Gagal menghapus komunitas.'); }
  });
}

function handle_community_image_select(inputEl) {
  const files = Array.from((inputEl && inputEl.files) || []);
  $('#comm-post-error').addClass('hidden').text('');
  for (const f of files) {
    if (window.communityComposerImages.length >= 4) {
      $('#comm-post-error').removeClass('hidden').text('Maksimal 4 gambar dalam satu postingan.');
      break;
    }
    if (f.size > 5 * 1024 * 1024) {
      $('#comm-post-error').removeClass('hidden').text('Ukuran tiap gambar maksimal 5 MB.');
      continue;
    }
    window.communityComposerImages.push({
      file: f,
      url: URL.createObjectURL(f)
    });
  }
  if (inputEl) inputEl.value = '';
  render_community_composer_previews();
}

function render_community_composer_previews() {
  const $wrap = $('#comm-post-image-preview');
  const $grid = $('#comm-post-preview-grid');
  $grid.empty();
  if (!window.communityComposerImages.length) {
    $wrap.addClass('hidden');
    return;
  }
  window.communityComposerImages.forEach((item, idx) => {
    $grid.append(`
      <div class="composer-preview-item">
        <img src="${item.url}" alt="Preview"/>
        <button type="button" class="composer-preview-remove" onclick="remove_community_composer_image(${idx})">&times;</button>
      </div>
    `);
  });
  $wrap.removeClass('hidden');
}

function remove_community_composer_image(idx) {
  const item = window.communityComposerImages[idx];
  if (item && item.url) try { URL.revokeObjectURL(item.url); } catch (e) { }
  window.communityComposerImages.splice(idx, 1);
  render_community_composer_previews();
}

function submit_community_post() {
  const c = window.activeCommunity;
  if (!c) return;
  const content = ($('#comm-post-textarea').val() || '').trim();
  if (!content && !window.communityComposerImages.length) {
    $('#comm-post-error').removeClass('hidden').text('Tulis sesuatu atau pilih gambar terlebih dahulu.');
    return;
  }
  const fd = new FormData();
  fd.append('comment_give', content);
  fd.append('date_give', new Date().toISOString());
  window.communityComposerImages.forEach(item => fd.append('images', item.file));

  const $btn = $('#comm-post-submit-btn');
  $btn.prop('disabled', true).text('Mengirim...');
  $.ajax({
    type: 'POST',
    url: `/api/communities/${encodeURIComponent(c.slug)}/posts`,
    data: fd,
    contentType: false,
    processData: false,
    success: function (res) {
      $btn.prop('disabled', false).text('Kirim ke Circle');
      $('#comm-post-textarea').val('');
      window.communityComposerImages.forEach(x => { try { URL.revokeObjectURL(x.url); } catch (e) { } });
      window.communityComposerImages = [];
      render_community_composer_previews();
      load_community_posts();
    },
    error: function (xhr) {
      $btn.prop('disabled', false).text('Kirim ke Circle');
      handle_ajax_error(xhr, 'Gagal mengirim postingan komunitas.');
    }
  });
}

// ==========================================
// DIRECT MESSAGING (DM) & INBOX CONTROLLER
// ==========================================

window.dmState = {
  username: '',
  conversations: [],
  activeConvId: null,
  activeConversation: null,
  messages: [],
  messagesHasMore: false,
  messagesCursor: null,
  lastMessageId: null,
  replyTo: null,       // { _id, sender_id, content }
  editingMsgId: null,
  pollTimer: null,
  loadingMessages: false
};

function fetch_dm_unread_count() {
  $.ajax({
    type: 'GET',
    url: '/api/messages/unread_count',
    success: function (res) {
      if (res && res.result === 'success') {
        _update_dm_unread_badge(res.unread_count || 0);
      }
    }
  });
}

function _update_dm_unread_badge(count) {
  const $badge = $('#nav-dm-unread-badge');
  if (!$badge.length) return;
  if (count > 0) {
    $badge.text(count > 99 ? '99+' : count).removeClass('hidden');
  } else {
    $badge.addClass('hidden').text('');
  }
}

$(document).ready(function () {
  if ($('#nav-dm-unread-badge').length && !$('#dm-inbox-root').length) {
    fetch_dm_unread_count();
  }
});

function init_dm_inbox_page() {
  const $root = $('#dm-inbox-root');
  if (!$root.length) return;

  window.dmState.username = $root.attr('data-username') || '';
  const initialTo = ($root.attr('data-initial-to') || '').trim();
  const initialConv = ($root.attr('data-initial-conversation') || '').trim();

  load_dm_conversations(function () {
    if (initialTo) {
      start_or_open_dm_with_user(initialTo);
    } else if (initialConv) {
      open_dm_conversation(initialConv);
    }
  });

  // Adaptive HTTP polling saat tab aktif untuk pesan masuk & read receipt realtime-like
  if (window.dmState.pollTimer) {
    clearInterval(window.dmState.pollTimer);
  }
  window.dmState.pollTimer = setInterval(function () {
    if (document.hidden) return;
    poll_dm_updates();
  }, 4000);
}

function open_new_dm_modal() {
  $('#new-dm-error').addClass('hidden').text('');
  $('#new-dm-username').val('');
  $('#new-dm-modal').removeClass('hidden');
  setTimeout(function () { $('#new-dm-username').focus(); }, 50);
}

function close_new_dm_modal() {
  $('#new-dm-modal').addClass('hidden');
}

function submit_start_new_dm(e) {
  if (e) e.preventDefault();
  const uname = ($('#new-dm-username').val() || '').trim().replace(/^@/, '');
  if (!uname) return;

  const $btn = $('#new-dm-submit-btn');
  $btn.prop('disabled', true).text('Membuka...');
  $('#new-dm-error').addClass('hidden').text('');

  $.ajax({
    type: 'POST',
    url: '/api/messages/conversations',
    contentType: 'application/json',
    data: JSON.stringify({ recipient: uname }),
    success: function (res) {
      $btn.prop('disabled', false).text('Buka Obrolan');
      if (res.result === 'success' && res.conversation) {
        close_new_dm_modal();
        load_dm_conversations(function () {
          open_dm_conversation(res.conversation._id);
        });
      } else {
        $('#new-dm-error').removeClass('hidden').text(res.msg || 'Gagal membuka percakapan.');
      }
    },
    error: function (xhr) {
      $btn.prop('disabled', false).text('Buka Obrolan');
      const msg = (xhr.responseJSON && xhr.responseJSON.msg) ? xhr.responseJSON.msg : 'Gagal membuka percakapan.';
      $('#new-dm-error').removeClass('hidden').text(msg);
    }
  });
}

function start_or_open_dm_with_user(username) {
  if (!username) return;
  $.ajax({
    type: 'POST',
    url: '/api/messages/conversations',
    contentType: 'application/json',
    data: JSON.stringify({ recipient: username }),
    success: function (res) {
      if (res.result === 'success' && res.conversation) {
        load_dm_conversations(function () {
          open_dm_conversation(res.conversation._id);
        });
      }
    },
    error: function (xhr) {
      const msg = (xhr.responseJSON && xhr.responseJSON.msg) ? xhr.responseJSON.msg : 'Tidak dapat memulai percakapan dengan pengguna ini.';
      alert(msg);
    }
  });
}

function load_dm_conversations(onDone) {
  $.ajax({
    type: 'GET',
    url: '/api/messages/conversations?limit=50',
    success: function (res) {
      if (res.result === 'success') {
        window.dmState.conversations = res.conversations || [];
        render_dm_conversations_list(window.dmState.conversations);
        const totalUnread = window.dmState.conversations.reduce((acc, c) => acc + (c.unread_count || 0), 0);
        _update_dm_unread_badge(totalUnread);
      }
      if (typeof onDone === 'function') onDone();
    },
    error: function (xhr) {
      if (xhr.status === 401) {
        window.location.href = '/login';
        return;
      }
      $('#dm-conversations-list').html('<div class="p-6 text-center text-error font-body-sm">Gagal memuat percakapan.</div>');
      if (typeof onDone === 'function') onDone();
    }
  });
}

function filter_dm_conversations(query) {
  const q = String(query || '').trim().toLowerCase().replace(/^@/, '');
  if (!q) {
    render_dm_conversations_list(window.dmState.conversations);
    return;
  }
  const filtered = window.dmState.conversations.filter(c => {
    const o = c.other_user || {};
    return (o.username || '').toLowerCase().includes(q)
      || (o.profile_name || '').toLowerCase().includes(q)
      || (c.last_message_preview || '').toLowerCase().includes(q);
  });
  render_dm_conversations_list(filtered);
}

function render_dm_conversations_list(list) {
  const $box = $('#dm-conversations-list');
  if (!list || list.length === 0) {
    $box.html(`
      <div class="p-8 text-center">
        <span class="material-symbols-outlined text-[40px] text-outline-variant mb-2 block mx-auto">chat_bubble_outline</span>
        <p class="font-label-md text-label-md text-on-surface mb-1">Belum ada percakapan</p>
        <p class="font-body-sm text-body-sm text-on-surface-variant mb-4">Kirim pesan langsung ke pengguna lain untuk memulai obrolan.</p>
        <button type="button" onclick="open_new_dm_modal()" class="px-4 py-1.5 rounded-full bg-primary-container text-on-primary font-label-sm text-label-sm border-0 cursor-pointer">Pesan Baru</button>
      </div>
    `);
    return;
  }

  let html = '';
  list.forEach(c => {
    const o = c.other_user || {};
    const isActive = (window.dmState.activeConvId === c._id);
    const avatar = sanitizeAvatarUrl(o.profile_pic_real);
    const safeName = escapeHtml(o.profile_name || o.username);
    const safeUser = escapeHtml(o.username);
    const timeStr = c.last_message_at ? time2str(new Date(c.last_message_at)) : '';
    const preview = c.last_message_preview ? escapeHtml(c.last_message_preview) : '<span class="italic text-outline">Belum ada pesan</span>';
    const unreadPill = c.unread_count > 0
      ? `<span class="px-1.5 py-0.5 rounded-full bg-primary-container text-on-primary text-[10px] font-bold shrink-0">${c.unread_count > 99 ? '99+' : c.unread_count}</span>`
      : '';
    const blockedTag = c.is_blocked ? '<span class="text-[10px] text-error font-semibold ml-1">[Diblokir]</span>' : '';

    html += `
      <button type="button"
              onclick="open_dm_conversation('${escapeHtml(c._id)}')"
              class="w-full text-left px-space-md py-3 flex items-center gap-3 border-0 cursor-pointer transition-colors ${isActive ? 'bg-secondary-container/70' : 'bg-transparent hover:bg-surface-container-low'}">
        <img src="${avatar}" alt="${safeName}" class="w-11 h-11 rounded-full object-cover shrink-0" onerror="this.src='/static/profile_pics/profile_placeholder.png'"/>
        <div class="flex-1 min-w-0">
          <div class="flex items-center justify-between gap-2">
            <span class="font-label-md text-label-md text-on-surface truncate ${c.unread_count > 0 ? 'font-bold' : ''}">${safeName}${blockedTag}</span>
            <span class="font-caption text-caption text-on-surface-variant shrink-0">${escapeHtml(timeStr)}</span>
          </div>
          <div class="flex items-center justify-between gap-2 mt-0.5">
            <span class="font-body-sm text-body-sm truncate ${c.unread_count > 0 ? 'text-on-surface font-semibold' : 'text-on-surface-variant'}">${preview}</span>
            ${unreadPill}
          </div>
        </div>
      </button>
    `;
  });
  $box.html(html);
}

function back_to_dm_inbox() {
  window.dmState.activeConvId = null;
  window.dmState.activeConversation = null;
  clear_dm_composer_context();
  $('#dm-list-pane').removeClass('hidden').addClass('flex');
  $('#dm-chat-pane').addClass('hidden').removeClass('flex');
  render_dm_conversations_list(window.dmState.conversations);
}

function open_dm_conversation(convId) {
  if (!convId) return;
  window.dmState.activeConvId = convId;
  window.dmState.messages = [];
  window.dmState.messagesCursor = null;
  window.dmState.messagesHasMore = false;
  window.dmState.lastMessageId = null;
  clear_dm_composer_context();

  // Responsive mobile view transition: tampilkan chat pane, sembunyikan list pane di layar kecil
  $('#dm-list-pane').addClass('hidden md:flex');
  $('#dm-chat-pane').removeClass('hidden').addClass('flex');
  $('#dm-chat-empty').addClass('hidden');
  $('#dm-active-chat').removeClass('hidden').addClass('flex');

  $('#dm-messages-container').html('<div class="text-center py-8 text-on-surface-variant font-body-sm"><i class="fa fa-spinner fa-spin text-xl text-primary mr-2"></i> Memuat pesan...</div>');
  render_dm_conversations_list(window.dmState.conversations);

  load_dm_messages(convId, null, function () {
    mark_dm_conversation_read(convId);
  });
}

function _apply_dm_conversation_header(conv) {
  if (!conv) return;
  window.dmState.activeConversation = conv;
  const o = conv.other_user || {};
  $('#dm-header-profile-link').attr('href', `/user/${encodeURIComponent(o.username || '')}`);
  $('#dm-header-avatar').attr('src', sanitizeAvatarUrl(o.profile_pic_real));
  $('#dm-header-name').text(o.profile_name || o.username || '');
  $('#dm-header-username').text(`@${o.username || ''}`);

  let badges = '';
  if (conv.is_blocked) {
    badges += '<span class="px-2.5 py-0.5 rounded-full bg-error-container text-on-error-container text-[11px] font-semibold">Diblokir</span>';
  } else if (!o.is_active) {
    badges += '<span class="px-2.5 py-0.5 rounded-full bg-surface-container text-on-surface-variant text-[11px] font-semibold">Tidak Aktif</span>';
  }
  $('#dm-header-badges').html(badges);

  if (conv.can_message) {
    $('#dm-blocked-banner').addClass('hidden').text('');
    $('#dm-composer-form').removeClass('hidden');
  } else {
    $('#dm-blocked-banner').removeClass('hidden').text(conv.restriction_reason || 'Pengiriman pesan saat ini dibatasi.');
    $('#dm-composer-form').addClass('hidden');
  }
}

function load_dm_messages(convId, cursor, onDone) {
  if (window.dmState.loadingMessages) return;
  window.dmState.loadingMessages = true;

  const url = `/api/messages/conversations/${encodeURIComponent(convId)}/messages?limit=30${cursor ? `&cursor=${encodeURIComponent(cursor)}` : ''}`;
  $.ajax({
    type: 'GET',
    url: url,
    success: function (res) {
      window.dmState.loadingMessages = false;
      if (res.result !== 'success') return;
      if (res.conversation) {
        _apply_dm_conversation_header(res.conversation);
      }

      const incoming = res.messages || [];
      window.dmState.messagesHasMore = Boolean(res.has_more);
      window.dmState.messagesCursor = res.next_cursor || null;

      if (cursor) {
        const $scroll = $('#dm-messages-scroll');
        const prevHeight = $scroll[0] ? $scroll[0].scrollHeight : 0;
        window.dmState.messages = incoming.concat(window.dmState.messages);
        render_dm_messages_thread();
        if ($scroll[0]) {
          $scroll[0].scrollTop = $scroll[0].scrollHeight - prevHeight;
        }
      } else {
        window.dmState.messages = incoming;
        render_dm_messages_thread();
        _scroll_dm_to_bottom();
      }

      if (window.dmState.messages.length > 0) {
        window.dmState.lastMessageId = window.dmState.messages[window.dmState.messages.length - 1]._id;
      }
      if (typeof onDone === 'function') onDone();
    },
    error: function (xhr) {
      window.dmState.loadingMessages = false;
      handle_ajax_error(xhr, 'Gagal memuat pesan.');
    }
  });
}

function load_older_dm_messages() {
  if (!window.dmState.activeConvId || !window.dmState.messagesHasMore || !window.dmState.messagesCursor) return;
  load_dm_messages(window.dmState.activeConvId, window.dmState.messagesCursor);
}

function _scroll_dm_to_bottom() {
  const el = document.getElementById('dm-messages-scroll');
  if (el) {
    el.scrollTop = el.scrollHeight;
  }
}

function render_dm_messages_thread() {
  const $wrap = $('#dm-messages-container');
  if (window.dmState.messagesHasMore && window.dmState.messagesCursor) {
    $('#dm-load-older-wrap').removeClass('hidden');
  } else {
    $('#dm-load-older-wrap').addClass('hidden');
  }

  if (!window.dmState.messages.length) {
    $wrap.html('<div class="text-center py-10 text-on-surface-variant font-body-sm">Belum ada pesan. Mulailah menyapa!</div>');
    return;
  }

  let html = '';
  window.dmState.messages.forEach(m => {
    html += render_dm_message_bubble(m);
  });
  $wrap.html(html);
}

function render_dm_message_bubble(m) {
  const isMine = Boolean(m.is_mine);
  const timeStr = m.created_at ? _format_hhmm(m.created_at) : '';
  const editedTag = m.is_edited ? '<span class="italic opacity-75 ml-1">· diedit</span>' : '';
  const readReceipt = isMine
    ? (m.is_read
      ? '<span class="ml-1 text-emerald-700 font-semibold" title="Dibaca">✓✓ Dibaca</span>'
      : '<span class="ml-1 opacity-75" title="Terkirim">✓ Terkirim</span>')
    : '';

  let replyHtml = '';
  if (m.reply_to_snapshot && m.reply_to_snapshot.content) {
    replyHtml = `
      <div class="mb-1.5 px-2.5 py-1 rounded-lg text-[11px] border-l-2 ${isMine ? 'bg-black/15 border-white/60 text-on-primary/90' : 'bg-surface-container-low border-primary/60 text-on-surface-variant'}">
        <div class="font-bold">@${escapeHtml(m.reply_to_snapshot.sender_id)}</div>
        <div class="truncate">${escapeHtml(m.reply_to_snapshot.content)}</div>
      </div>
    `;
  }

  const bubbleColors = isMine
    ? 'bg-primary-container text-on-primary rounded-2xl rounded-br-sm'
    : 'bg-surface-container-lowest text-on-surface border border-outline-variant/30 rounded-2xl rounded-bl-sm';

  const editBtn = m.can_edit
    ? `<button type="button" onclick="start_edit_dm_message('${escapeHtml(m._id)}')" class="p-1 rounded-full hover:bg-surface-container text-on-surface-variant border-0 bg-transparent cursor-pointer" title="Edit pesan"><span class="material-symbols-outlined text-[15px]">edit</span></button>`
    : '';

  return `
    <div class="dm-msg-row flex flex-col ${isMine ? 'items-end' : 'items-start'}" id="dm-msg-${escapeHtml(m._id)}">
      <div class="flex items-end gap-1.5 max-w-[82%] sm:max-w-[72%] ${isMine ? 'flex-row-reverse' : 'flex-row'}">
        <div class="px-3.5 py-2 shadow-sm ${bubbleColors}">
          ${replyHtml}
          <div class="font-body-sm text-body-sm whitespace-pre-wrap break-words leading-relaxed" id="dm-msg-content-${escapeHtml(m._id)}">${escapeHtml(m.content)}</div>
        </div>
        <div class="dm-msg-actions opacity-0 transition-opacity flex items-center gap-0.5 shrink-0">
          <button type="button" onclick="start_reply_dm_message('${escapeHtml(m._id)}')" class="p-1 rounded-full hover:bg-surface-container text-on-surface-variant border-0 bg-transparent cursor-pointer" title="Balas"><span class="material-symbols-outlined text-[15px]">reply</span></button>
          <button type="button" onclick="copy_dm_message('${escapeHtml(m._id)}')" class="p-1 rounded-full hover:bg-surface-container text-on-surface-variant border-0 bg-transparent cursor-pointer" title="Salin teks"><span class="material-symbols-outlined text-[15px]">content_copy</span></button>
          ${editBtn}
          <button type="button" onclick="delete_dm_message_for_self('${escapeHtml(m._id)}')" class="p-1 rounded-full hover:bg-error-container text-on-surface-variant hover:text-error border-0 bg-transparent cursor-pointer" title="Hapus untuk saya"><span class="material-symbols-outlined text-[15px]">delete</span></button>
        </div>
      </div>
      <div class="font-caption text-[11px] text-on-surface-variant mt-0.5 px-1 flex items-center">
        <span>${escapeHtml(timeStr)}</span>${editedTag}${readReceipt}
      </div>
    </div>
  `;
}

function handle_dm_input_keydown(e) {
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault();
    submit_dm_message(e);
  }
}

function start_reply_dm_message(msgId) {
  const m = window.dmState.messages.find(x => x._id === msgId);
  if (!m) return;
  window.dmState.editingMsgId = null;
  window.dmState.replyTo = { _id: m._id, sender_id: m.sender_id, content: m.content };
  $('#dm-context-title').text(`Membalas @${m.sender_id}`);
  $('#dm-context-snippet').text(m.content);
  $('#dm-composer-context').removeClass('hidden');
  $('#dm-message-input').focus();
}

function start_edit_dm_message(msgId) {
  const m = window.dmState.messages.find(x => x._id === msgId);
  if (!m || !m.can_edit) return;
  window.dmState.replyTo = null;
  window.dmState.editingMsgId = m._id;
  $('#dm-context-title').text('Mengedit pesan');
  $('#dm-context-snippet').text(m.content);
  $('#dm-composer-context').removeClass('hidden');
  $('#dm-message-input').val(m.content).focus();
}

function clear_dm_composer_context() {
  window.dmState.replyTo = null;
  window.dmState.editingMsgId = null;
  $('#dm-composer-context').addClass('hidden');
  $('#dm-context-title').text('');
  $('#dm-context-snippet').text('');
}

function copy_dm_message(msgId) {
  const m = window.dmState.messages.find(x => x._id === msgId);
  if (!m) return;
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(m.content).then(function () {
      $('#dm-send-status').text('Teks pesan disalin.');
      setTimeout(function () { $('#dm-send-status').text(''); }, 2000);
    });
  } else {
    const tmp = document.createElement('textarea');
    tmp.value = m.content;
    document.body.appendChild(tmp);
    tmp.select();
    document.execCommand('copy');
    document.body.removeChild(tmp);
    $('#dm-send-status').text('Teks pesan disalin.');
    setTimeout(function () { $('#dm-send-status').text(''); }, 2000);
  }
}

function delete_dm_message_for_self(msgId) {
  if (!confirm('Hapus pesan ini untuk Anda? Pesan tetap terlihat bagi lawan bicara.')) return;
  $.ajax({
    type: 'DELETE',
    url: `/api/messages/${encodeURIComponent(msgId)}`,
    success: function (res) {
      if (res.result === 'success') {
        window.dmState.messages = window.dmState.messages.filter(x => x._id !== msgId);
        render_dm_messages_thread();
        load_dm_conversations();
      }
    },
    error: function (xhr) { handle_ajax_error(xhr, 'Gagal menghapus pesan.'); }
  });
}

function submit_dm_message(e) {
  if (e) e.preventDefault();
  const convId = window.dmState.activeConvId;
  if (!convId) return;

  const content = ($('#dm-message-input').val() || '').trim();
  $('#dm-send-error').addClass('hidden').text('');
  if (!content) return;
  if (content.length > 2000) {
    $('#dm-send-error').removeClass('hidden').text('Panjang pesan maksimal 2.000 karakter.');
    return;
  }

  const $btn = $('#dm-send-btn');
  $btn.prop('disabled', true).addClass('opacity-60');
  $('#dm-send-status').text(window.dmState.editingMsgId ? 'Menyimpan perubahan...' : 'Mengirim...');

  if (window.dmState.editingMsgId) {
    const editId = window.dmState.editingMsgId;
    $.ajax({
      type: 'PUT',
      url: `/api/messages/${encodeURIComponent(editId)}`,
      contentType: 'application/json',
      data: JSON.stringify({ content: content }),
      success: function (res) {
        $btn.prop('disabled', false).removeClass('opacity-60');
        $('#dm-send-status').text('');
        if (res.result === 'success' && res.message) {
          const idx = window.dmState.messages.findIndex(x => x._id === editId);
          if (idx !== -1) window.dmState.messages[idx] = res.message;
          $('#dm-message-input').val('');
          clear_dm_composer_context();
          render_dm_messages_thread();
          load_dm_conversations();
        }
      },
      error: function (xhr) {
        $btn.prop('disabled', false).removeClass('opacity-60');
        $('#dm-send-status').text('');
        const msg = (xhr.responseJSON && xhr.responseJSON.msg) ? xhr.responseJSON.msg : 'Gagal mengedit pesan.';
        $('#dm-send-error').removeClass('hidden').text(msg);
      }
    });
    return;
  }

  const payload = { content: content };
  if (window.dmState.replyTo && window.dmState.replyTo._id) {
    payload.reply_to_id = window.dmState.replyTo._id;
  }

  $.ajax({
    type: 'POST',
    url: `/api/messages/conversations/${encodeURIComponent(convId)}/messages`,
    contentType: 'application/json',
    data: JSON.stringify(payload),
    success: function (res) {
      $btn.prop('disabled', false).removeClass('opacity-60');
      $('#dm-send-status').text('');
      if (res.result === 'success' && res.message && res.message.delivered) {
        $('#dm-message-input').val('');
        clear_dm_composer_context();
        window.dmState.messages.push(res.message);
        window.dmState.lastMessageId = res.message._id;
        render_dm_messages_thread();
        _scroll_dm_to_bottom();
        load_dm_conversations();
      }
    },
    error: function (xhr) {
      $btn.prop('disabled', false).removeClass('opacity-60');
      $('#dm-send-status').text('');
      const msg = (xhr.responseJSON && xhr.responseJSON.msg) ? xhr.responseJSON.msg : 'Gagal mengirim pesan.';
      $('#dm-send-error').removeClass('hidden').text(msg);
    }
  });
}

function mark_dm_conversation_read(convId) {
  if (!convId) return;
  $.post(`/api/messages/conversations/${encodeURIComponent(convId)}/read`, function (res) {
    if (res && res.result === 'success') {
      _update_dm_unread_badge(res.unread_count || 0);
      if (typeof fetch_unread_notifications_count === 'function') fetch_unread_notifications_count();
      const targetConv = window.dmState.conversations.find(c => c._id === convId);
      if (targetConv) {
        targetConv.unread_count = 0;
        render_dm_conversations_list(window.dmState.conversations);
      }
    }
  });
}

function poll_dm_updates() {
  load_dm_conversations();
  const convId = window.dmState.activeConvId;
  if (!convId) return;

  const afterId = window.dmState.lastMessageId;
  if (afterId) {
    $.ajax({
      type: 'GET',
      url: `/api/messages/conversations/${encodeURIComponent(convId)}/messages?after_id=${encodeURIComponent(afterId)}&limit=30`,
      success: function (res) {
        if (res && res.result === 'success' && Array.isArray(res.messages) && res.messages.length > 0) {
          res.messages.forEach(nm => {
            if (!window.dmState.messages.some(m => m._id === nm._id)) {
              window.dmState.messages.push(nm);
            }
          });
          window.dmState.lastMessageId = window.dmState.messages[window.dmState.messages.length - 1]._id;
          render_dm_messages_thread();
          _scroll_dm_to_bottom();
          mark_dm_conversation_read(convId);
        }
      }
    });
  }
}

// ==========================================
// POST & PROFILE ANALYTICS + IMPRESSION TRACKER
// ==========================================

window._sentImpressionPostIds = window._sentImpressionPostIds || new Set();
window._queuedImpressionPostIds = window._queuedImpressionPostIds || new Set();
window._impressionDwellTimers = window._impressionDwellTimers || {};
window._impressionFlushTimer = null;
window._postImpressionObserver = null;

function flush_post_impressions() {
  const ids = Array.from(window._queuedImpressionPostIds || []);
  if (!ids.length) return;
  window._queuedImpressionPostIds.clear();

  // Kirim dalam chunk max 50 tanpa memblokir UI
  for (let i = 0; i < ids.length; i += 50) {
    const chunk = ids.slice(i, i + 50);
    $.ajax({
      type: 'POST',
      url: '/api/analytics/impressions',
      contentType: 'application/json',
      data: JSON.stringify({ post_ids: chunk })
    });
  }
}

function queue_post_impression(postId) {
  if (!postId || window._sentImpressionPostIds.has(postId)) return;
  window._sentImpressionPostIds.add(postId);
  window._queuedImpressionPostIds.add(postId);
  clearTimeout(window._impressionFlushTimer);
  window._impressionFlushTimer = setTimeout(flush_post_impressions, 500);
}

function observe_post_impressions() {
  if (typeof IntersectionObserver === 'undefined') return;
  if (!window._postImpressionObserver) {
    window._postImpressionObserver = new IntersectionObserver(function (entries) {
      entries.forEach(entry => {
        const pid = entry.target.getAttribute('data-post-analytics-id');
        if (!pid) return;
        if (entry.isIntersecting && entry.intersectionRatio >= 0.5 && document.visibilityState !== 'hidden') {
          if (!window._sentImpressionPostIds.has(pid) && !window._impressionDwellTimers[pid]) {
            window._impressionDwellTimers[pid] = setTimeout(function () {
              delete window._impressionDwellTimers[pid];
              queue_post_impression(pid);
            }, 600);
          }
        } else {
          if (window._impressionDwellTimers[pid]) {
            clearTimeout(window._impressionDwellTimers[pid]);
            delete window._impressionDwellTimers[pid];
          }
        }
      });
    }, { threshold: 0.5 });
  }

  document.querySelectorAll('[data-post-analytics-id]').forEach(el => {
    if (!el.dataset.analyticsObserved) {
      el.dataset.analyticsObserved = '1';
      window._postImpressionObserver.observe(el);
    }
  });
}

function init_post_impression_tracker() {
  observe_post_impressions();
  if (typeof MutationObserver === 'undefined') return;
  ['post-box', 'explore-posts-box', 'community-posts-box', 'bookmarks-box'].forEach(containerId => {
    const container = document.getElementById(containerId);
    if (container && !container.dataset.analyticsMutObserved) {
      container.dataset.analyticsMutObserved = '1';
      const mo = new MutationObserver(function () {
        observe_post_impressions();
      });
      mo.observe(container, { childList: true });
    }
  });
}

$(document).ready(function () {
  init_post_impression_tracker();
});

function track_profile_visit(username) {
  if (!username) return;
  $.ajax({
    type: 'POST',
    url: '/api/analytics/profile-visits',
    contentType: 'application/json',
    data: JSON.stringify({ username: username })
  });
}

// --- Analytics Dashboards ---

window.analyticsState = {
  range: '30d',
  topPage: 1
};

function _metric_card_html(label, value, subLabel = '') {
  return `
    <div class="p-space-md bg-surface-container-lowest rounded-xl shadow-sm border border-outline-variant/25">
      <div class="font-caption text-caption text-on-surface-variant mb-1">${escapeHtml(label)}</div>
      <div class="font-headline-sm text-xl font-bold text-primary">${escapeHtml(String(value))}</div>
      ${subLabel ? `<div class="font-caption text-[11px] text-outline mt-1">${escapeHtml(subLabel)}</div>` : ''}
    </div>
  `;
}

function _breakdown_row_html(label, count, maxVal) {
  const pct = maxVal > 0 ? Math.min(100, Math.round((count / maxVal) * 100)) : 0;
  return `
    <div class="flex flex-col gap-1">
      <div class="flex items-center justify-between text-xs font-semibold text-on-surface">
        <span>${escapeHtml(label)}</span>
        <span>${count}</span>
      </div>
      <div class="w-full h-2 rounded-full bg-surface-container overflow-hidden">
        <div class="h-full rounded-full bg-primary-container transition-all" style="width:${pct}%"></div>
      </div>
    </div>
  `;
}

function _render_analytics_svg_chart(containerSelector, series, seriesAKey, seriesALabel, seriesBKey, seriesBLabel) {
  const $el = $(containerSelector);
  if (!$el.length) return;
  if (!Array.isArray(series) || series.length === 0) {
    $el.html('<div class="text-center py-10 text-on-surface-variant font-body-sm">Belum ada data pada rentang ini.</div>');
    return;
  }

  const maxDataPoints = 30;
  const sliced = series.length > maxDataPoints ? series.slice(series.length - maxDataPoints) : series;
  const maxVal = Math.max(1, ...sliced.map(d => Math.max(Number(d[seriesAKey] || 0), Number(d[seriesBKey] || 0))));

  const width = 520;
  const height = 175;
  const padBottom = 26;
  const plotHeight = height - padBottom - 10;
  const step = width / sliced.length;
  const barW = Math.max(3, Math.min(12, (step - 4) / 2));

  let barsSvg = '';
  let labelsSvg = '';
  const labelEvery = Math.max(1, Math.ceil(sliced.length / 6));

  sliced.forEach((pt, idx) => {
    const valA = Number(pt[seriesAKey] || 0);
    const valB = Number(pt[seriesBKey] || 0);
    const hA = Math.round((valA / maxVal) * plotHeight);
    const hB = Math.round((valB / maxVal) * plotHeight);
    const xBase = idx * step + (step - barW * 2 - 2) / 2;
    const yA = 10 + (plotHeight - hA);
    const yB = 10 + (plotHeight - hB);

    barsSvg += `<rect x="${xBase.toFixed(1)}" y="${yA.toFixed(1)}" width="${barW.toFixed(1)}" height="${Math.max(1, hA)}" rx="2" fill="#583030"><title>${escapeHtml(pt.date)} · ${escapeHtml(seriesALabel)}: ${valA}</title></rect>`;
    barsSvg += `<rect x="${(xBase + barW + 2).toFixed(1)}" y="${yB.toFixed(1)}" width="${barW.toFixed(1)}" height="${Math.max(1, hB)}" rx="2" fill="#cf9897"><title>${escapeHtml(pt.date)} · ${escapeHtml(seriesBLabel)}: ${valB}</title></rect>`;

    if (idx % labelEvery === 0 || idx === sliced.length - 1) {
      const shortDate = String(pt.date || '').slice(5);
      labelsSvg += `<text x="${(xBase + barW).toFixed(1)}" y="${height - 6}" text-anchor="middle" font-size="10" fill="#6b605d">${escapeHtml(shortDate)}</text>`;
    }
  });

  $el.html(`
    <div class="flex items-center gap-4 mb-2 text-xs text-on-surface-variant">
      <span class="inline-flex items-center gap-1.5"><span class="w-2.5 h-2.5 rounded-sm bg-primary-container inline-block"></span>${escapeHtml(seriesALabel)}</span>
      <span class="inline-flex items-center gap-1.5"><span class="w-2.5 h-2.5 rounded-sm bg-on-primary-container inline-block"></span>${escapeHtml(seriesBLabel)}</span>
    </div>
    <svg viewBox="0 0 ${width} ${height}" class="w-full h-44 overflow-visible" role="img" aria-label="Grafik analitik harian">
      <line x1="0" y1="${10 + plotHeight}" x2="${width}" y2="${10 + plotHeight}" stroke="#e3e2e0" stroke-width="1"/>
      ${barsSvg}
      ${labelsSvg}
    </svg>
  `);
}

function init_profile_analytics_page() {
  switch_analytics_range('30d');
}

function switch_analytics_range(rangeKey) {
  window.analyticsState.range = rangeKey;
  $('.ar-btn').removeClass('bg-primary-container text-on-primary').addClass('bg-surface-container text-on-surface-variant');
  $(`.ar-btn[data-range="${rangeKey}"]`).removeClass('bg-surface-container text-on-surface-variant').addClass('bg-primary-container text-on-primary');

  const labels = { '7d': '7 Hari Terakhir', '30d': '30 Hari Terakhir', '90d': '90 Hari Terakhir', 'all': 'Semua Waktu' };
  $('#analytics-period-label').text(labels[rangeKey] || rangeKey);
  $('#analytics-error-banner').addClass('hidden').text('');

  load_profile_analytics_overview(rangeKey);
  load_profile_analytics_growth(rangeKey);
  load_top_performing_posts(1);
}

function load_profile_analytics_overview(rangeKey) {
  $.ajax({
    type: 'GET',
    url: `/api/analytics/profile?range=${encodeURIComponent(rangeKey)}`,
    success: function (res) {
      if (res.result !== 'success') return;
      const life = res.overview_lifetime || {};
      const per = res.period_summary || {};

      const rateText = life.engagement_rate_available ? `${life.engagement_rate}%` : 'Belum tersedia';
      const rateSub = life.engagement_rate_available ? 'Interaksi / Tayangan' : '0 tayangan tercatat';

      $('#analytics-overview-grid').html([
        _metric_card_html('Total Followers', life.total_followers || 0),
        _metric_card_html('Total Following', life.total_following || 0),
        _metric_card_html('Total Postingan', life.total_posts || 0),
        _metric_card_html('Total Tayangan', life.total_impressions || 0, 'Sejak fitur aktif'),
        _metric_card_html('Total Likes', life.total_likes_received || 0),
        _metric_card_html('Total Komentar', life.total_comments_received || 0),
        _metric_card_html('Kunjungan Profil', life.total_profile_visits || 0, 'Sejak fitur aktif'),
        _metric_card_html('Engagement Rate', rateText, rateSub),
      ].join(''));

      const perRate = per.engagement_rate_available ? `${per.engagement_rate}%` : 'Belum tersedia';
      $('#analytics-recent-activity').html([
        _metric_card_html('Follower Baru', per.new_followers || 0),
        _metric_card_html('Post Dipublikasikan', per.posts_published || 0),
        _metric_card_html('Tayangan Periode', per.impressions || 0),
        _metric_card_html('Kunjungan Profil', per.profile_visits || 0),
        _metric_card_html('Engagement Periode', per.total_engagement || 0),
        _metric_card_html('Rate Periode', perRate),
      ].join(''));

      const maxBr = Math.max(1, per.reactions_received || 0, per.comments_received || 0, per.reposts_received || 0, per.quotes_received || 0, per.bookmarks_received || 0);
      $('#analytics-engagement-breakdown').html([
        _breakdown_row_html('Reaksi (Like, Bintang, Jempol)', per.reactions_received || 0, maxBr),
        _breakdown_row_html('Komentar & Balasan', per.comments_received || 0, maxBr),
        _breakdown_row_html('Repost', per.reposts_received || 0, maxBr),
        _breakdown_row_html('Quote Post', per.quotes_received || 0, maxBr),
        _breakdown_row_html('Bookmark', per.bookmarks_received || 0, maxBr),
      ].join(''));

      const notes = res.tracking_notes || {};
      let noteText = notes.follower_history_note || '';
      if (notes.legacy_untimestamped_reactions > 0) {
        noteText += ` (${notes.legacy_untimestamped_reactions} reaksi lama tidak memiliki timestamp sehingga hanya dihitung pada total seumur hidup.)`;
      }
      $('#analytics-transparency-note').text(noteText);
    },
    error: function (xhr) {
      if (xhr.status === 401) { window.location.href = '/login'; return; }
      const msg = (xhr.responseJSON && xhr.responseJSON.msg) ? xhr.responseJSON.msg : 'Gagal memuat analitik profil.';
      $('#analytics-error-banner').removeClass('hidden').text(msg);
    }
  });
}

function load_profile_analytics_growth(rangeKey) {
  $.ajax({
    type: 'GET',
    url: `/api/analytics/profile/growth?range=${encodeURIComponent(rangeKey)}`,
    success: function (res) {
      if (res.result !== 'success') return;
      const series = res.series || [];
      _render_analytics_svg_chart('#analytics-performance-chart', series, 'impressions', 'Tayangan', 'engagement', 'Engagement');
      _render_analytics_svg_chart('#analytics-growth-chart', series, 'new_followers', 'Follower Baru', 'profile_visits', 'Kunjungan Profil');
    }
  });
}

function load_top_performing_posts(page) {
  page = Math.max(1, page || 1);
  window.analyticsState.topPage = page;
  const sortBy = $('#top-posts-sort-select').val() || 'engagement';
  const rangeKey = window.analyticsState.range || '30d';

  $.ajax({
    type: 'GET',
    url: `/api/analytics/profile/top-posts?range=${encodeURIComponent(rangeKey)}&sort=${encodeURIComponent(sortBy)}&page=${page}&limit=5`,
    success: function (res) {
      if (res.result !== 'success') return;
      const posts = res.posts || [];
      const $box = $('#analytics-top-posts-list');
      if (!posts.length) {
        $box.html('<div class="text-center py-6 text-on-surface-variant font-body-sm">Belum ada postingan untuk dianalisis.</div>');
        $('#top-posts-pagination').addClass('hidden');
        return;
      }

      let html = '';
      posts.forEach(p => {
        const snippet = escapeHtml(p.comment || (p.images_count ? `[${p.images_count} Gambar]` : '(Postingan)'));
        const rateStr = p.engagement_rate_available ? `${p.engagement_rate}% ER` : 'ER -';
        const pollBadgeHtml = p.post_type === 'poll'
          ? `<span class="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-secondary-container text-on-secondary-container text-[10px] font-semibold mr-1.5">Polling · ${Number(p.poll_votes || 0)} suara</span>`
          : '';
        html += `
          <div class="p-space-md rounded-xl bg-surface-container-low/60 border border-outline-variant/30 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
            <div class="min-w-0 flex-1">
              <p class="font-body-sm text-body-sm text-on-surface font-medium line-clamp-2 m-0">${pollBadgeHtml}${snippet}</p>
              <div class="font-caption text-caption text-on-surface-variant mt-1 flex flex-wrap gap-3">
                <span>${p.impressions} tayangan</span>
                <span>${p.likes} likes</span>
                <span>${p.comments} komentar</span>
                <span>${p.reposts + p.quotes} repost/quote</span>
                ${p.post_type === 'poll' ? `<span>${Number(p.poll_votes || 0)} suara polling</span>` : ''}
                <span class="font-semibold text-primary">${rateStr}</span>
              </div>
            </div>
            <div class="flex items-center gap-2 shrink-0">
              <a href="/post/${encodeURIComponent(p._id)}" class="px-3 py-1 rounded-full bg-surface-container text-on-surface font-caption text-xs no-underline hover:bg-surface-container-high">Lihat Post</a>
              <a href="/analytics/posts/${encodeURIComponent(p._id)}" class="px-3 py-1 rounded-full bg-primary-container text-on-primary font-caption text-xs no-underline hover:bg-primary">Detail</a>
            </div>
          </div>
        `;
      });
      $box.html(html);

      const $pag = $('#top-posts-pagination');
      if (res.total_posts > res.limit) {
        $pag.removeClass('hidden');
        $('#top-posts-page-info').text(`Halaman ${res.page} (${res.total_posts} postingan)`);
        $('#top-posts-prev').prop('disabled', res.page <= 1).toggleClass('opacity-40', res.page <= 1);
        $('#top-posts-next').prop('disabled', !res.has_more).toggleClass('opacity-40', !res.has_more);
      } else {
        $pag.addClass('hidden');
      }
    }
  });
}

function load_post_analytics(postId, rangeKey) {
  rangeKey = rangeKey || '30d';
  $('.pa-range-btn').removeClass('bg-primary-container text-on-primary').addClass('bg-surface-container text-on-surface-variant');
  $(`.pa-range-btn[data-range="${rangeKey}"]`).removeClass('bg-surface-container text-on-surface-variant').addClass('bg-primary-container text-on-primary');

  $.ajax({
    type: 'GET',
    url: `/api/analytics/posts/${encodeURIComponent(postId)}?range=${encodeURIComponent(rangeKey)}`,
    success: function (res) {
      if (res.result !== 'success') return;
      const p = res.post || {};
      const life = res.lifetime || {};
      const per = res.period || {};

      const dateStr = p.date ? time2str(new Date(p.date)) : '-';
      $('#post-analytics-preview').html(`
        <div class="font-caption text-caption text-on-surface-variant mb-1">Dipublikasikan: ${escapeHtml(dateStr)}</div>
        <p class="font-body-md text-body-md text-on-surface whitespace-pre-wrap m-0">${escapeHtml(p.comment || '(Lampiran gambar tanpa teks)')}</p>
      `);

      const rateStr = life.engagement_rate_available ? `${life.engagement_rate}%` : 'Belum tersedia';
      const rateSub = life.engagement_rate_available ? 'Total Interaksi / Tayangan' : 'Tayangan = 0';
      $('#post-analytics-overview').html([
        _metric_card_html('Total Tayangan', life.impressions || 0, `${life.unique_viewers || 0} unique viewers`),
        _metric_card_html('Total Engagement', life.total_engagement || 0),
        _metric_card_html('Engagement Rate', rateStr, rateSub),
        _metric_card_html('Total Bookmarks', life.bookmarks || 0),
      ].join(''));

      const maxBr = Math.max(1, life.total_reactions || 0, life.comments || 0, life.reposts || 0, life.quotes || 0, life.bookmarks || 0);
      $('#post-analytics-breakdown').html([
        _breakdown_row_html(`Reaksi (Likes: ${life.likes || 0}, Stars: ${life.stars || 0}, Thumbs: ${life.thumbs || 0})`, life.total_reactions || 0, maxBr),
        _breakdown_row_html('Komentar & Balasan', life.comments || 0, maxBr),
        _breakdown_row_html('Repost', life.reposts || 0, maxBr),
        _breakdown_row_html('Quote Post', life.quotes || 0, maxBr),
        _breakdown_row_html('Bookmark', life.bookmarks || 0, maxBr),
      ].join(''));
      $('#post-analytics-formula-note').text(`Rumus: ${res.engagement_formula}`);

      const perRate = per.engagement_rate_available ? `${per.engagement_rate}%` : 'Belum tersedia';
      $('#post-analytics-period').html([
        _metric_card_html('Tayangan Periode', per.impressions || 0),
        _metric_card_html('Interaksi Periode', per.total_engagement || 0),
        _metric_card_html('Komentar Baru', per.comments || 0),
        _metric_card_html('Engagement Rate', perRate),
      ].join(''));

      _render_analytics_svg_chart('#post-analytics-chart', res.performance_series || [], 'impressions', 'Tayangan', 'engagement', 'Engagement');

      const $pollSection = $('#post-analytics-poll-section');
      if ($pollSection.length) {
        if (res.poll_analytics) {
          const pa = res.poll_analytics;
          $pollSection.removeClass('hidden');
          $('#post-analytics-poll-status-badge')
            .text(pa.is_closed ? 'Ditutup' : 'Aktif')
            .attr('class', pa.is_closed
              ? 'px-2.5 py-0.5 rounded-full text-xs font-semibold bg-surface-container-high text-on-surface-variant'
              : 'px-2.5 py-0.5 rounded-full text-xs font-semibold bg-primary-container text-on-primary');

          const partText = pa.participation_rate_available ? `${pa.participation_rate}%` : 'Belum tersedia';
          const partSub = pa.participation_rate_available ? 'Total Suara / Tayangan' : 'Tayangan = 0';
          $('#post-analytics-poll-metrics').html([
            _metric_card_html('Total Suara', pa.total_votes || 0),
            _metric_card_html('Suara Periode', pa.period_votes || 0),
            _metric_card_html('Partisipasi Polling', partText, partSub),
            _metric_card_html('Status Polling', pa.is_closed ? 'Berakhir' : 'Berjalan'),
          ].join(''));

          let optHtml = '';
          (pa.options || []).forEach(opt => {
            const pct = Number(opt.percentage || 0);
            optHtml += _breakdown_row_html(`${opt.text} (${pct}%)`, opt.votes || 0, Math.max(1, pa.total_votes || 0));
          });
          $('#post-analytics-poll-options').html(optHtml);
        } else {
          $pollSection.addClass('hidden');
        }
      }
    },
    error: function (xhr) {
      handle_ajax_error(xhr, 'Gagal memuat detail analitik postingan.');
    }
  });
}

// ==========================================
// POLLS & VOTING SYSTEM UI / AJAX
// ==========================================

window.composerPollMode = false;
window.pollLoadingMap = {};

function toggle_composer_poll_mode(forceState) {
  const nextState = typeof forceState === 'boolean' ? forceState : !window.composerPollMode;
  window.composerPollMode = nextState;

  const $builder = $('#post-poll-builder');
  const $btn = $('#post-poll-toggle-btn');
  const $textarea = $('#post-textarea');

  if (nextState) {
    $builder.removeClass('hidden');
    $btn.addClass('bg-secondary-container text-primary font-semibold');
    $textarea.attr('placeholder', 'Tulis pertanyaan polling Anda...');
    if ($('#poll-options-inputs .poll-option-row').length < 2) {
      reset_poll_option_inputs();
    }
  } else {
    $builder.addClass('hidden');
    $btn.removeClass('bg-secondary-container text-primary font-semibold');
    $textarea.attr('placeholder', "What's on your mind?");
    reset_poll_option_inputs();
    $('#poll-duration-select').val('24h');
  }
}

function reset_poll_option_inputs() {
  const $wrap = $('#poll-options-inputs');
  if (!$wrap.length) return;
  $wrap.empty();
  add_poll_option_input();
  add_poll_option_input();
}

function add_poll_option_input(initialVal) {
  const $wrap = $('#poll-options-inputs');
  if (!$wrap.length) return;
  const curCount = $wrap.find('.poll-option-row').length;
  if (curCount >= 6) return;

  const idx = curCount + 1;
  const rowHtml = `
    <div class="flex items-center gap-2 poll-option-row">
      <input type="text"
             maxlength="100"
             value="${escapeHtml(initialVal || '')}"
             placeholder="Pilihan ${idx}"
             class="poll-option-input flex-1 bg-surface-container-lowest rounded-lg px-3 py-1.5 font-body-sm text-body-sm text-on-surface placeholder:text-on-surface-variant border border-outline-variant/60 focus:outline-none focus:ring-1 focus:ring-primary-container" />
      <button type="button"
              onclick="remove_poll_option_input(this)"
              class="poll-remove-option-btn p-1 rounded-full hover:bg-error-container text-on-surface-variant hover:text-error border-0 bg-transparent cursor-pointer ${curCount < 2 ? 'hidden' : ''}"
              title="Hapus pilihan"
              aria-label="Hapus pilihan">
        <span class="material-symbols-outlined text-[18px]">close</span>
      </button>
    </div>
  `;
  $wrap.append(rowHtml);
  sync_poll_builder_controls();
}

function remove_poll_option_input(btnEl) {
  const $wrap = $('#poll-options-inputs');
  if ($wrap.find('.poll-option-row').length <= 2) return;
  $(btnEl).closest('.poll-option-row').remove();
  sync_poll_builder_controls();
}

function sync_poll_builder_controls() {
  const $rows = $('#poll-options-inputs .poll-option-row');
  const count = $rows.length;
  $rows.each(function (i) {
    $(this).find('.poll-option-input').attr('placeholder', `Pilihan ${i + 1}`);
    $(this).find('.poll-remove-option-btn').toggleClass('hidden', count <= 2);
  });
  $('#poll-add-option-btn')
    .prop('disabled', count >= 6)
    .toggleClass('opacity-50 cursor-not-allowed', count >= 6);
}

function submit_composer_poll(questionText, totalImages) {
  const question = (questionText || '').trim();
  if (!question) {
    show_composer_error('Pertanyaan polling wajib diisi.');
    $('#post-textarea').focus();
    return;
  }
  if (question.length > 500) {
    show_composer_error('Panjang pertanyaan polling maksimal 500 karakter.');
    return;
  }
  if (totalImages > COMPOSER_MAX_IMAGES) {
    show_composer_error(`Maksimal ${COMPOSER_MAX_IMAGES} gambar per postingan.`);
    return;
  }

  const options = [];
  const seenNorm = new Set();
  let hasEmpty = false;
  let hasDuplicate = false;

  $('#poll-options-inputs .poll-option-input').each(function () {
    const val = ($(this).val() || '').trim();
    if (!val) {
      hasEmpty = true;
      return false;
    }
    const norm = val.replace(/\s+/g, ' ').toLowerCase();
    if (seenNorm.has(norm)) {
      hasDuplicate = true;
      return false;
    }
    seenNorm.add(norm);
    options.push(val);
  });

  if (hasEmpty) {
    show_composer_error('Semua kolom pilihan polling wajib diisi.');
    return;
  }
  if (hasDuplicate) {
    show_composer_error('Pilihan polling tidak boleh duplikat.');
    return;
  }
  if (options.length < 2 || options.length > 6) {
    show_composer_error('Polling harus memiliki 2 hingga 6 pilihan.');
    return;
  }

  const duration = $('#poll-duration-select').val() || '24h';
  const selectedCommunityId = ($('#post-community-select').val() || '').trim();

  const fd = new FormData();
  fd.append('post_type', 'poll');
  fd.append('question', question);
  fd.append('comment_give', question);
  fd.append('options', JSON.stringify(options));
  fd.append('duration', duration);
  fd.append('date_give', new Date().toISOString());
  if (selectedCommunityId) {
    fd.append('community_id', selectedCommunityId);
  }
  window.composerImages.forEach(item => {
    fd.append('images', item.file);
  });

  const $btn = $('#post-submit-btn');
  const originalHtml = $btn.html();
  $btn.prop('disabled', true).addClass('opacity-75 cursor-not-allowed')
    .html('<i class="fa fa-spinner fa-spin text-[13px]"></i><span>Mengunggah...</span>');

  $.ajax({
    type: 'POST',
    url: '/api/polls',
    data: fd,
    contentType: false,
    processData: false,
    success: function (res) {
      if (res.result === 'success') {
        reset_composer_draft_mode();
        toggle_composer_poll_mode(false);
        fetch_drafts_count();
        get_posts('', window.currentFeedTab || 'following', '', false);
      } else {
        show_composer_error(res.msg || 'Gagal membuat polling.');
      }
    },
    error: function (xhr) {
      if (xhr.status === 401) {
        window.location.href = '/login';
        return;
      }
      const msg = (xhr.responseJSON && xhr.responseJSON.msg) ? xhr.responseJSON.msg : 'Gagal membuat polling.';
      show_composer_error(msg);
    },
    complete: function () {
      $btn.prop('disabled', false).removeClass('opacity-75 cursor-not-allowed').html(originalHtml);
    }
  });
}

function format_poll_remaining_time(poll) {
  if (!poll || poll.is_closed) {
    return 'Polling berakhir';
  }
  const secs = Math.max(0, Number(poll.remaining_seconds || 0));
  if (secs <= 0 && poll.ends_at) {
    const diffMs = new Date(poll.ends_at).getTime() - Date.now();
    if (diffMs <= 0) return 'Polling berakhir';
    return _format_secs_remaining(Math.floor(diffMs / 1000));
  }
  return _format_secs_remaining(secs);
}

function _format_secs_remaining(secs) {
  if (secs <= 0) return 'Polling berakhir';
  const days = Math.floor(secs / 86400);
  if (days >= 1) return `Sisa ${days} hari`;
  const hours = Math.floor(secs / 3600);
  if (hours >= 1) return `Sisa ${hours} jam`;
  const mins = Math.max(1, Math.floor(secs / 60));
  return `Sisa ${mins} menit`;
}

function render_poll_card_html(postObj, targetPostId, isStitch) {
  const poll = postObj && postObj.poll ? postObj.poll : null;
  if (!poll || !Array.isArray(poll.options)) return '';

  const isClosed = Boolean(poll.is_closed);
  const isOwner = Boolean(poll.is_owner || postObj.is_mine);
  const hasVoted = Boolean(poll.has_voted && poll.user_vote);
  const showResults = hasVoted || isClosed || isOwner;
  const totalVotes = Number(poll.total_votes || 0);
  const timeLabel = format_poll_remaining_time(poll);

  const postCommentClean = String(postObj.comment || '').trim();
  const questionClean = String(poll.question || '').trim();
  const showQuestionHeader = Boolean(questionClean && questionClean !== postCommentClean);

  let optionsHtml = '';
  poll.options.forEach(opt => {
    const optId = String(opt.id || '');
    const optText = escapeHtml(opt.text || '');
    const votes = Number(opt.votes || 0);
    const pct = Number(opt.percentage || 0);
    const pctDisplay = Number.isInteger(pct) ? `${pct}%` : `${pct.toFixed(1)}%`;
    const isSelected = Boolean(hasVoted && poll.user_vote === optId);
    const isInteractive = !isClosed && !isOwner;

    const progressWidth = showResults ? `${Math.min(100, Math.max(0, pct))}%` : '0%';
    const checkIcon = isSelected
      ? `<span class="material-symbols-outlined text-[16px] text-primary shrink-0">check_circle</span>`
      : (!showResults && isInteractive
        ? `<span class="w-4 h-4 rounded-full border border-outline inline-block shrink-0"></span>`
        : '');

    const metaHtml = showResults
      ? `<div class="poll-option-meta">
           <span class="text-on-surface-variant text-[11px]">${votes} suara</span>
           <span class="font-bold text-on-surface min-w-[38px] text-right">${pctDisplay}</span>
         </div>`
      : '';

    const clickAttr = isInteractive
      ? `onclick="vote_poll_option('${escapeHtml(targetPostId)}', '${escapeHtml(optId)}', event)"`
      : 'disabled aria-disabled="true"';

    optionsHtml += `
      <button type="button"
              ${clickAttr}
              class="poll-option-btn ${isSelected ? 'is-selected' : ''}"
              data-option-id="${escapeHtml(optId)}"
              aria-pressed="${isSelected ? 'true' : 'false'}">
        <div class="poll-option-progress" style="width:${progressWidth}"></div>
        <div class="poll-option-content">
          ${checkIcon}
          <span class="font-label-md text-body-sm text-on-surface ${isSelected ? 'font-bold text-primary' : 'font-medium'} truncate">${optText}</span>
        </div>
        ${metaHtml}
      </button>
    `;
  });

  const statusPill = isClosed
    ? `<span class="px-2 py-0.5 rounded-full bg-surface-container-high text-on-surface-variant font-semibold text-[11px]">Ditutup</span>`
    : `<span class="px-2 py-0.5 rounded-full bg-secondary-container text-on-secondary-container font-semibold text-[11px]">Aktif</span>`;

  const unvoteBtn = (hasVoted && !isClosed && !isOwner)
    ? `<button type="button" onclick="remove_poll_vote('${escapeHtml(targetPostId)}', event)" class="font-caption text-caption text-primary hover:underline border-0 bg-transparent cursor-pointer p-0">Cabut suara</button>`
    : '';

  const ownerNote = isOwner && !isClosed
    ? `<span class="font-caption text-caption text-on-surface-variant italic">Pemilik polling</span>`
    : '';

  return `
    <div class="poll-card" id="poll-card-${escapeHtml(targetPostId)}" data-poll-post-id="${escapeHtml(targetPostId)}">
      ${showQuestionHeader ? `<p class="font-label-md text-body-sm font-semibold text-on-surface mb-2 mt-0">${escapeHtml(questionClean)}</p>` : ''}
      <div class="flex flex-col gap-2">
        ${optionsHtml}
      </div>
      <div id="poll-error-${escapeHtml(targetPostId)}" class="hidden mt-2 px-2.5 py-1 rounded-lg bg-error-container text-on-error-container font-caption text-xs"></div>
      <div class="flex items-center justify-between gap-2 flex-wrap mt-2.5 pt-2 border-t border-outline-variant/30 font-caption text-caption text-on-surface-variant">
        <div class="flex items-center gap-2 flex-wrap">
          <span class="font-semibold text-on-surface">${totalVotes} suara</span>
          <span>·</span>
          <span>${escapeHtml(timeLabel)}</span>
          ${statusPill}
        </div>
        <div class="flex items-center gap-2">
          ${unvoteBtn}
          ${ownerNote}
        </div>
      </div>
    </div>
  `;
}

function _rerender_poll_container(postId, updatedPoll) {
  if (!postId || !updatedPoll) return;
  window.postsCache = window.postsCache || {};
  const existingPost = window.postsCache[postId] || { _id: postId, post_type: 'poll' };
  existingPost.poll = updatedPoll;
  window.postsCache[postId] = existingPost;

  const $containers = $(`[id="post-poll-container-${postId}"]`);
  $containers.each(function () {
    const isStitch = !$(this).closest('.box').length;
    $(this).html(render_poll_card_html(existingPost, postId, isStitch));
  });
}

function vote_poll_option(postId, optionId, event) {
  if (event) event.stopPropagation();
  if (!postId || !optionId || window.pollLoadingMap[postId]) return;

  window.pollLoadingMap[postId] = true;
  const $card = $(`[id="poll-card-${postId}"]`);
  const $err = $(`[id="poll-error-${postId}"]`);
  $err.addClass('hidden').text('');

  // Loading state on buttons
  $card.find('.poll-option-btn').prop('disabled', true).addClass('opacity-75');

  $.ajax({
    type: 'POST',
    url: `/api/polls/${encodeURIComponent(postId)}/vote`,
    contentType: 'application/json',
    data: JSON.stringify({ option_id: optionId }),
    success: function (res) {
      if (res.result === 'success' && res.poll) {
        _rerender_poll_container(postId, res.poll);
      } else {
        $err.removeClass('hidden').text(res.msg || 'Gagal mencatat suara.');
        refresh_poll_results(postId);
      }
    },
    error: function (xhr) {
      if (xhr.status === 401) {
        window.location.href = '/login';
        return;
      }
      const msg = (xhr.responseJSON && xhr.responseJSON.msg) ? xhr.responseJSON.msg : 'Gagal mencatat suara.';
      if (xhr.responseJSON && xhr.responseJSON.poll) {
        _rerender_poll_container(postId, xhr.responseJSON.poll);
        $(`[id="poll-error-${postId}"]`).removeClass('hidden').text(msg);
      } else {
        $card.find('.poll-option-btn').prop('disabled', false).removeClass('opacity-75');
        $err.removeClass('hidden').text(msg);
      }
    },
    complete: function () {
      window.pollLoadingMap[postId] = false;
    }
  });
}

function remove_poll_vote(postId, event) {
  if (event) event.stopPropagation();
  if (!postId || window.pollLoadingMap[postId]) return;

  window.pollLoadingMap[postId] = true;
  const $card = $(`[id="poll-card-${postId}"]`);
  const $err = $(`[id="poll-error-${postId}"]`);
  $err.addClass('hidden').text('');
  $card.find('.poll-option-btn').prop('disabled', true).addClass('opacity-75');

  $.ajax({
    type: 'DELETE',
    url: `/api/polls/${encodeURIComponent(postId)}/vote`,
    success: function (res) {
      if (res.result === 'success' && res.poll) {
        _rerender_poll_container(postId, res.poll);
      } else {
        $err.removeClass('hidden').text(res.msg || 'Gagal mencabut suara.');
        $card.find('.poll-option-btn').prop('disabled', false).removeClass('opacity-75');
      }
    },
    error: function (xhr) {
      if (xhr.status === 401) {
        window.location.href = '/login';
        return;
      }
      const msg = (xhr.responseJSON && xhr.responseJSON.msg) ? xhr.responseJSON.msg : 'Gagal mencabut suara.';
      $card.find('.poll-option-btn').prop('disabled', false).removeClass('opacity-75');
      $err.removeClass('hidden').text(msg);
    },
    complete: function () {
      window.pollLoadingMap[postId] = false;
    }
  });
}

function refresh_poll_results(postId) {
  if (!postId) return;
  $.ajax({
    type: 'GET',
    url: `/api/polls/${encodeURIComponent(postId)}/results`,
    success: function (res) {
      if (res.result === 'success' && res.poll) {
        _rerender_poll_container(postId, res.poll);
      }
    }
  });
}

// ==========================================
// SCHEDULED POSTS & CONTENT CALENDAR CONTROLLERS
// ==========================================

window.composerScheduleMode = false;
window.scheduledPostsState = {
  status: 'scheduled',
  page: 1,
  hasMore: false,
  loading: false,
  cache: {},
};
window.editScheduleState = {
  postId: '',
  existingImages: [],
  newFiles: [],
};
window.calendarState = {
  view: 'month',
  cursorDate: new Date(),
  timezone: 'UTC',
  cache: {},
};

function get_browser_timezone_info() {
  let tzName = 'UTC';
  try {
    tzName = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
  } catch (e) { }
  const offsetMinutes = -new Date().getTimezoneOffset();
  return { tzName, offsetMinutes };
}

function _to_local_datetime_input_val(dateObj) {
  const pad = n => String(n).padStart(2, '0');
  return `${dateObj.getFullYear()}-${pad(dateObj.getMonth() + 1)}-${pad(dateObj.getDate())}T${pad(dateObj.getHours())}:${pad(dateObj.getMinutes())}`;
}

function toggle_composer_schedule_mode(forceState) {
  const nextState = typeof forceState === 'boolean' ? forceState : !window.composerScheduleMode;
  window.composerScheduleMode = nextState;

  const $panel = $('#post-schedule-panel');
  const $btn = $('#post-schedule-toggle-btn');
  if (!$panel.length) return;

  if (nextState) {
    $panel.removeClass('hidden');
    $btn.addClass('bg-secondary-container text-primary font-semibold');
    const tzInfo = get_browser_timezone_info();
    $('#post-schedule-tz-label').text(tzInfo.tzName);
    const nowPlus5m = new Date(Date.now() + 5 * 60000);
    const defaultDt = new Date(Date.now() + 60 * 60000);
    defaultDt.setSeconds(0, 0);
    const $input = $('#post-schedule-datetime');
    $input.attr('min', _to_local_datetime_input_val(nowPlus5m));
    if (!$input.val()) {
      $input.val(_to_local_datetime_input_val(defaultDt));
    }
    update_composer_schedule_preview();
  } else {
    $panel.addClass('hidden');
    $btn.removeClass('bg-secondary-container text-primary font-semibold');
  }
}

function update_composer_schedule_preview() {
  const raw = ($('#post-schedule-datetime').val() || '').trim();
  const $preview = $('#post-schedule-preview-text');
  if (!$preview.length) return;
  if (!raw) {
    $preview.text('Pilih tanggal dan jam di masa depan untuk menjadwalkan postingan ini.').removeClass('text-error').addClass('text-on-surface-variant');
    return;
  }
  const dt = new Date(raw);
  if (isNaN(dt.getTime()) || dt.getTime() <= Date.now()) {
    $preview.text('Waktu jadwal harus berada di masa depan.').removeClass('text-on-surface-variant').addClass('text-error');
    return;
  }
  const tzInfo = get_browser_timezone_info();
  $preview.text(`Akan dipublikasikan pada ${dt.toLocaleString('id-ID', { dateStyle: 'full', timeStyle: 'short' })} (${tzInfo.tzName}).`)
    .removeClass('text-error').addClass('text-on-surface-variant');
}

function submit_scheduled_post() {
  hide_composer_error();
  $('#post-composer-schedule-success').addClass('hidden');
  if (window.draftState && window.draftState.timer) {
    clearTimeout(window.draftState.timer);
    window.draftState.timer = null;
  }

  const content = ($('#post-textarea').val() || '').trim();
  const totalImages = (window.composerExistingImages || []).length + (window.composerImages || []).length;
  const rawDt = ($('#post-schedule-datetime').val() || '').trim();

  if (!rawDt) {
    show_composer_error('Pilih tanggal dan waktu publikasi terlebih dahulu.');
    $('#post-schedule-datetime').focus();
    return;
  }
  const parsedDt = new Date(rawDt);
  if (isNaN(parsedDt.getTime()) || parsedDt.getTime() <= Date.now()) {
    show_composer_error('Waktu jadwal publikasi harus berada di masa depan.');
    $('#post-schedule-datetime').focus();
    return;
  }

  if (!window.composerPollMode && !content && totalImages === 0) {
    show_composer_error('Isi postingan atau minimal satu gambar wajib diisi.');
    $('#post-textarea').focus();
    return;
  }
  if (content.length > 5000) {
    show_composer_error('Panjang postingan maksimal 5.000 karakter.');
    return;
  }
  if (totalImages > COMPOSER_MAX_IMAGES) {
    show_composer_error(`Maksimal ${COMPOSER_MAX_IMAGES} gambar per postingan.`);
    return;
  }

  const tzInfo = get_browser_timezone_info();
  const fd = new FormData();
  fd.append('scheduled_at', parsedDt.toISOString());
  fd.append('timezone', tzInfo.tzName);
  fd.append('tz_offset', String(tzInfo.offsetMinutes));
  fd.append('comment_give', content);

  const selectedCommunityId = ($('#post-community-select').val() || '').trim();
  if (selectedCommunityId) {
    fd.append('community_id', selectedCommunityId);
  }
  if (window.draftState && window.draftState.draftId) {
    fd.append('draft_id', window.draftState.draftId);
    fd.append('keep_images', JSON.stringify((window.composerExistingImages || []).map(img => img.filename)));
  }

  if (window.composerPollMode) {
    const options = [];
    $('#poll-options-inputs .poll-option-input').each(function () {
      const val = ($(this).val() || '').trim();
      if (val) options.push(val);
    });
    fd.append('post_type', 'poll');
    fd.append('question', content);
    fd.append('options', JSON.stringify(options));
    fd.append('duration', $('#poll-duration-select').val() || '24h');
  }

  (window.composerImages || []).forEach(item => {
    fd.append('images', item.file);
  });

  const $btn = $('#post-schedule-confirm-btn');
  const origHtml = $btn.html();
  $btn.prop('disabled', true).addClass('opacity-75').html('<i class="fa fa-spinner fa-spin text-[13px]"></i><span>Menyimpan...</span>');

  $.ajax({
    type: 'POST',
    url: '/api/posts/schedule',
    data: fd,
    contentType: false,
    processData: false,
    success: function (res) {
      if (res.result === 'success') {
        reset_composer_draft_mode();
        if (window.composerPollMode) toggle_composer_poll_mode(false);
        toggle_composer_schedule_mode(false);
        $('#post-schedule-datetime').val('');
        fetch_drafts_count();
        const localStr = res.post && res.post.scheduled_local ? `${res.post.scheduled_local.local_datetime} (${res.post.scheduled_local.timezone})` : parsedDt.toLocaleString('id-ID');
        $('#post-composer-schedule-success-text').text(`Terjadwal untuk ${localStr}.`);
        $('#post-composer-schedule-success').removeClass('hidden');
      } else {
        show_composer_error(res.msg || 'Gagal menjadwalkan postingan.');
      }
    },
    error: function (xhr) {
      if (xhr.status === 401) {
        window.location.href = '/login';
        return;
      }
      const msg = (xhr.responseJSON && xhr.responseJSON.msg) ? xhr.responseJSON.msg : 'Gagal menjadwalkan postingan.';
      show_composer_error(msg);
    },
    complete: function () {
      $btn.prop('disabled', false).removeClass('opacity-75').html(origHtml);
    }
  });
}

function _scheduled_status_badge_html(status) {
  if (status === 'scheduled') {
    return `<span class="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full bg-amber-100 text-amber-800 font-label-sm text-label-sm font-semibold"><span class="material-symbols-outlined text-[14px]">schedule</span>Terjadwal</span>`;
  }
  if (status === 'published') {
    return `<span class="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full bg-emerald-100 text-emerald-800 font-label-sm text-label-sm font-semibold"><span class="material-symbols-outlined text-[14px]">check_circle</span>Dipublikasikan</span>`;
  }
  if (status === 'failed') {
    return `<span class="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full bg-error-container text-on-error-container font-label-sm text-label-sm font-semibold"><span class="material-symbols-outlined text-[14px]">error</span>Gagal</span>`;
  }
  if (status === 'cancelled') {
    return `<span class="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full bg-surface-container text-on-surface-variant font-label-sm text-label-sm font-semibold"><span class="material-symbols-outlined text-[14px]">cancel</span>Dibatalkan</span>`;
  }
  return `<span class="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full bg-secondary-container text-on-secondary-container font-label-sm text-label-sm font-semibold">${escapeHtml(status)}</span>`;
}

function init_scheduled_posts_page() {
  const tzInfo = get_browser_timezone_info();
  if (!window.sweeterUserTimezone || window.sweeterUserTimezone === 'UTC') {
    window.sweeterUserTimezone = tzInfo.tzName;
  }
  $('#scheduled-tz-display').text(window.sweeterUserTimezone);

  const $fileInput = $('#edit-schedule-file-input');
  if ($fileInput.length) {
    $fileInput.on('change', function () {
      const files = Array.from(this.files || []);
      this.value = '';
      for (const f of files) {
        if (window.editScheduleState.existingImages.length + window.editScheduleState.newFiles.length >= COMPOSER_MAX_IMAGES) {
          break;
        }
        window.editScheduleState.newFiles.push(f);
      }
      render_edit_schedule_images();
    });
  }

  load_scheduled_posts(1, false);
}

function switch_scheduled_status_tab(status) {
  window.scheduledPostsState.status = status || 'scheduled';
  window.scheduledPostsState.page = 1;
  $('.sched-status-tab').each(function () {
    const active = $(this).attr('data-status') === window.scheduledPostsState.status;
    $(this)
      .toggleClass('bg-secondary-container text-on-secondary-container font-semibold', active)
      .toggleClass('bg-surface-container text-on-surface-variant', !active);
  });
  load_scheduled_posts(1, false);
}

function load_scheduled_posts(page = 1, append = false) {
  if (window.scheduledPostsState.loading) return;
  window.scheduledPostsState.loading = true;
  $('#scheduled-error-banner').addClass('hidden');

  const tzInfo = get_browser_timezone_info();
  const tzParam = window.sweeterUserTimezone || tzInfo.tzName;
  const st = window.scheduledPostsState.status || 'scheduled';

  if (!append) {
    $('#scheduled-load-more-container').addClass('hidden');
    $('#scheduled-posts-box').html(`
      <div class="text-center text-on-surface-variant py-8 font-body-sm">
        <i class="fa fa-spinner fa-spin text-xl text-primary mr-2"></i> Memuat antrean terjadwal…
      </div>
    `);
  }

  $.ajax({
    type: 'GET',
    url: `/api/posts/scheduled?status=${encodeURIComponent(st)}&page=${page}&limit=20&tz=${encodeURIComponent(tzParam)}&tz_offset=${tzInfo.offsetMinutes}`,
    success: function (res) {
      if (res.result !== 'success') {
        $('#scheduled-error-text').text(res.msg || 'Gagal memuat jadwal postingan.');
        $('#scheduled-error-banner').removeClass('hidden');
        return;
      }
      const posts = res.posts || [];
      window.scheduledPostsState.page = res.page || 1;
      window.scheduledPostsState.hasMore = Boolean(res.has_more);

      if (res.counts) {
        $('#sched-cnt-scheduled').text(res.counts.scheduled || 0);
        $('#sched-cnt-failed').text(res.counts.failed || 0);
        $('#sched-cnt-cancelled').text(res.counts.cancelled || 0);
        const $badge = $('#scheduled-count-badge');
        if ($badge.length) {
          $badge.text(res.counts.scheduled || 0).toggleClass('hidden', !(res.counts.scheduled > 0));
        }
      }

      if (!append) $('#scheduled-posts-box').empty();
      if (!posts.length && !append) {
        $('#scheduled-posts-box').html(`
          <div class="bg-surface-container-lowest rounded-2xl p-8 text-center shadow-sm border border-outline-variant/25">
            <span class="material-symbols-outlined text-[42px] text-outline mb-2 block">event_busy</span>
            <h3 class="font-headline-sm text-headline-sm text-on-surface mb-1">Belum ada postingan pada kategori ini</h3>
            <p class="font-body-sm text-body-sm text-on-surface-variant mb-4">Buat postingan baru dan pilih ikon jam untuk menjadwalkan publikasi otomatis.</p>
            <a href="/?open_schedule=1" class="inline-flex items-center gap-1.5 px-5 py-2 rounded-full bg-primary-container text-on-primary font-label-md text-label-md no-underline">
              <span class="material-symbols-outlined text-[18px]">schedule_send</span>
              <span>Jadwalkan Postingan</span>
            </a>
          </div>
        `);
        $('#scheduled-load-more-container').addClass('hidden');
        return;
      }

      posts.forEach(p => {
        window.scheduledPostsState.cache[p._id] = p;
        $('#scheduled-posts-box').append(render_scheduled_post_card(p));
      });

      $('#scheduled-load-more-container').toggleClass('hidden', !window.scheduledPostsState.hasMore);
    },
    error: function (xhr) {
      if (xhr.status === 401) {
        window.location.href = '/login';
        return;
      }
      const msg = (xhr.responseJSON && xhr.responseJSON.msg) ? xhr.responseJSON.msg : 'Gagal memuat postingan terjadwal.';
      $('#scheduled-error-text').text(msg);
      $('#scheduled-error-banner').removeClass('hidden');
    },
    complete: function () {
      window.scheduledPostsState.loading = false;
    }
  });
}

function load_more_scheduled_posts() {
  if (!window.scheduledPostsState.hasMore || window.scheduledPostsState.loading) return;
  load_scheduled_posts((window.scheduledPostsState.page || 1) + 1, true);
}

function render_scheduled_post_card(p) {
  const id = escapeHtml(p._id);
  const statusBadge = _scheduled_status_badge_html(p.publication_status);
  const localLabel = p.scheduled_local && p.scheduled_local.local_datetime
    ? `${p.scheduled_local.local_datetime} (${p.scheduled_local.timezone})`
    : (p.scheduled_at || '-');
  const contentHtml = p.comment
    ? `<p class="font-body-md text-body-md text-on-surface mb-space-sm whitespace-pre-wrap break-words">${linkify_hashtags(escapeHtml(p.comment))}</p>`
    : `<p class="font-body-sm text-body-sm text-on-surface-variant italic mb-space-sm">(Postingan media tanpa teks)</p>`;
  const imagesHtml = render_post_images_html(p.images || [], `sched-${p._id}`, true);
  const errHtml = p.last_error
    ? `<div class="mb-space-sm px-3 py-1.5 rounded-lg bg-error-container text-on-error-container font-caption text-caption">Alasan gagal: ${escapeHtml(p.last_error)}</div>`
    : '';
  const commBadge = p.community_name
    ? `<span class="px-2 py-0.5 rounded-full bg-surface-container text-on-surface-variant font-caption text-caption">Komunitas: ${escapeHtml(p.community_name)}</span>`
    : '';
  const pollBadge = p.post_type === 'poll'
    ? `<span class="px-2 py-0.5 rounded-full bg-primary-fixed text-on-primary-fixed font-caption text-caption">Polling (${(p.poll && p.poll.options ? p.poll.options.length : 0)} opsi)</span>`
    : '';
  const canReturnDraft = p.post_type !== 'poll' && p.publication_status !== 'published';
  const canCancel = p.publication_status === 'scheduled' || p.publication_status === 'failed';

  return `
    <article id="sched-card-${id}" class="bg-surface-container-lowest rounded-xl p-space-md shadow-sm border border-outline-variant/25">
      <div class="flex items-center justify-between gap-2 flex-wrap mb-space-xs">
        <div class="flex items-center gap-2 flex-wrap">
          ${statusBadge}
          <span class="font-label-sm text-label-sm text-primary font-semibold flex items-center gap-1" title="UTC: ${escapeHtml(p.scheduled_at || '')}">
            <span class="material-symbols-outlined text-[15px]">event</span>
            <span>${escapeHtml(localLabel)}</span>
          </span>
          ${commBadge}
          ${pollBadge}
        </div>
        <span class="font-caption text-caption text-outline">Privasi: ${escapeHtml(p.privacy || 'public')}</span>
      </div>
      ${contentHtml}
      ${imagesHtml}
      ${errHtml}
      <div class="flex items-center justify-end gap-1.5 flex-wrap pt-space-sm mt-space-xs border-t border-surface-container-high/70">
        <button type="button" onclick="open_edit_schedule_modal('${id}')" class="px-3 py-1.5 rounded-full bg-surface-container hover:bg-surface-container-high text-on-surface font-label-sm text-label-sm border-0 cursor-pointer flex items-center gap-1">
          <span class="material-symbols-outlined text-[15px]">edit_calendar</span>
          <span>Edit &amp; Jadwal Ulang</span>
        </button>
        ${canReturnDraft ? `
        <button type="button" onclick="return_scheduled_post_to_draft('${id}')" class="px-3 py-1.5 rounded-full bg-surface-container hover:bg-surface-container-high text-on-surface font-label-sm text-label-sm border-0 cursor-pointer flex items-center gap-1">
          <span class="material-symbols-outlined text-[15px]">drafts</span>
          <span>Ke Draft</span>
        </button>` : ''}
        ${canCancel ? `
        <button type="button" onclick="cancel_scheduled_post('${id}')" class="px-3 py-1.5 rounded-full bg-error-container/60 hover:bg-error-container text-on-error-container font-label-sm text-label-sm border-0 cursor-pointer flex items-center gap-1">
          <span class="material-symbols-outlined text-[15px]">event_busy</span>
          <span>Batalkan</span>
        </button>` : ''}
        <button type="button" onclick="delete_scheduled_post_permanent('${id}')" class="px-3 py-1.5 rounded-full bg-error-container/70 hover:bg-error-container text-on-error-container font-label-sm text-label-sm border-0 cursor-pointer flex items-center gap-1" title="Hapus Permanen">
          <span class="material-symbols-outlined text-[15px]">delete</span>
          <span>Hapus</span>
        </button>
        <button type="button" id="btn-pub-now-${id}" onclick="publish_scheduled_post_now('${id}')" class="px-3.5 py-1.5 rounded-full bg-primary-container hover:bg-primary text-on-primary font-label-sm text-label-sm border-0 cursor-pointer shadow-sm flex items-center gap-1">
          <span class="material-symbols-outlined text-[15px]">send</span>
          <span>Publikasikan Sekarang</span>
        </button>
      </div>
    </article>
  `;
}

function open_edit_schedule_modal(postId) {
  const item = window.scheduledPostsState.cache[postId] || window.calendarState.cache[postId];
  if (!item) return;

  window.editScheduleState.postId = postId;
  window.editScheduleState.existingImages = Array.isArray(item.images) ? item.images.map(x => ({ ...x })) : [];
  window.editScheduleState.newFiles = [];

  $('#edit-schedule-post-id').val(postId);
  $('#edit-schedule-content').val(item.comment || '');
  $('#edit-schedule-privacy').val(item.privacy || 'public');
  $('#edit-schedule-error').addClass('hidden').text('');

  const tzInfo = get_browser_timezone_info();
  $('#edit-schedule-tz-badge').text(tzInfo.tzName);
  if (item.scheduled_at) {
    const dt = new Date(item.scheduled_at);
    if (!isNaN(dt.getTime())) {
      $('#edit-schedule-datetime').val(_to_local_datetime_input_val(dt));
    }
  }
  render_edit_schedule_images();
  $('#calendar-detail-modal').addClass('hidden');
  $('#edit-schedule-modal').removeClass('hidden');
}

function close_edit_schedule_modal() {
  $('#edit-schedule-modal').addClass('hidden');
}

function render_edit_schedule_images() {
  const $list = $('#edit-schedule-images-list');
  if (!$list.length) return;
  $list.empty();
  window.editScheduleState.existingImages.forEach((img, idx) => {
    $list.append(`
      <div class="relative rounded-lg overflow-hidden bg-surface-container h-20">
        <img src="${escapeHtml(img.url || ('/uploads/posts/' + img.filename))}" class="w-full h-full object-cover"/>
        <button type="button" onclick="window.editScheduleState.existingImages.splice(${idx}, 1); render_edit_schedule_images();"
                class="absolute top-1 right-1 w-5 h-5 rounded-full bg-black/70 text-white border-0 cursor-pointer flex items-center justify-center text-xs">&times;</button>
      </div>
    `);
  });
  window.editScheduleState.newFiles.forEach((file, idx) => {
    const objUrl = URL.createObjectURL(file);
    $list.append(`
      <div class="relative rounded-lg overflow-hidden bg-surface-container h-20">
        <img src="${objUrl}" class="w-full h-full object-cover"/>
        <button type="button" onclick="window.editScheduleState.newFiles.splice(${idx}, 1); render_edit_schedule_images();"
                class="absolute top-1 right-1 w-5 h-5 rounded-full bg-black/70 text-white border-0 cursor-pointer flex items-center justify-center text-xs">&times;</button>
      </div>
    `);
  });
}

function submit_edit_schedule_modal() {
  const postId = $('#edit-schedule-post-id').val();
  const content = ($('#edit-schedule-content').val() || '').trim();
  const rawDt = ($('#edit-schedule-datetime').val() || '').trim();
  const privacy = $('#edit-schedule-privacy').val() || 'public';

  if (!rawDt) {
    $('#edit-schedule-error').text('Waktu jadwal publikasi wajib diisi.').removeClass('hidden');
    return;
  }
  const dt = new Date(rawDt);
  if (isNaN(dt.getTime()) || dt.getTime() <= Date.now()) {
    $('#edit-schedule-error').text('Waktu jadwal baru harus berada di masa depan.').removeClass('hidden');
    return;
  }

  const tzInfo = get_browser_timezone_info();
  const fd = new FormData();
  fd.append('comment', content);
  fd.append('scheduled_at', dt.toISOString());
  fd.append('timezone', tzInfo.tzName);
  fd.append('tz_offset', String(tzInfo.offsetMinutes));
  fd.append('privacy', privacy);
  fd.append('keep_images', JSON.stringify(window.editScheduleState.existingImages.map(i => i.filename)));
  window.editScheduleState.newFiles.forEach(f => fd.append('images', f));

  const $btn = $('#edit-schedule-save-btn');
  $btn.prop('disabled', true);
  $.ajax({
    type: 'PUT',
    url: `/api/posts/${encodeURIComponent(postId)}/schedule`,
    data: fd,
    contentType: false,
    processData: false,
    success: function (res) {
      if (res.result === 'success') {
        close_edit_schedule_modal();
        if (window.isScheduledPostsPage) load_scheduled_posts(1, false);
        if (window.isContentCalendarPage) load_calendar_posts();
      } else {
        $('#edit-schedule-error').text(res.msg || 'Gagal memperbarui jadwal.').removeClass('hidden');
      }
    },
    error: function (xhr) {
      const msg = (xhr.responseJSON && xhr.responseJSON.msg) ? xhr.responseJSON.msg : 'Gagal memperbarui jadwal.';
      $('#edit-schedule-error').text(msg).removeClass('hidden');
    },
    complete: function () {
      $btn.prop('disabled', false);
    }
  });
}

function publish_scheduled_post_now(postId) {
  if (!confirm('Publikasikan postingan terjadwal ini sekarang juga?')) return;
  const $btn = $(`#btn-pub-now-${postId}`);
  $btn.prop('disabled', true);
  $.ajax({
    type: 'POST',
    url: `/api/posts/${encodeURIComponent(postId)}/publish-now`,
    success: function (res) {
      if (res.result === 'success') {
        $('#calendar-detail-modal').addClass('hidden');
        if (window.isScheduledPostsPage) load_scheduled_posts(1, false);
        if (window.isContentCalendarPage) load_calendar_posts();
      } else {
        alert(res.msg || 'Gagal memublikasikan postingan.');
      }
    },
    error: function (xhr) {
      handle_ajax_error(xhr, 'Gagal memublikasikan postingan.');
    },
    complete: function () {
      $btn.prop('disabled', false);
    }
  });
}

function cancel_scheduled_post(postId) {
  if (!confirm('Batalkan jadwal publikasi postingan ini? Konten akan disimpan pada tab Dibatalkan.')) return;
  $.ajax({
    type: 'DELETE',
    url: `/api/posts/${encodeURIComponent(postId)}/schedule`,
    success: function (res) {
      if (res.result === 'success') {
        $('#calendar-detail-modal').addClass('hidden');
        if (window.isScheduledPostsPage) load_scheduled_posts(1, false);
        if (window.isContentCalendarPage) load_calendar_posts();
      }
    },
    error: function (xhr) {
      handle_ajax_error(xhr, 'Gagal membatalkan jadwal.');
    }
  });
}

function return_scheduled_post_to_draft(postId) {
  $.ajax({
    type: 'POST',
    url: `/api/posts/${encodeURIComponent(postId)}/return-to-draft`,
    success: function (res) {
      if (res.result === 'success') {
        $('#calendar-detail-modal').addClass('hidden');
        fetch_drafts_count();
        if (window.isScheduledPostsPage) load_scheduled_posts(1, false);
        if (window.isContentCalendarPage) load_calendar_posts();
      }
    },
    error: function (xhr) {
      handle_ajax_error(xhr, 'Gagal mengembalikan ke draft.');
    }
  });
}

function delete_scheduled_post_permanent(postId) {
  if (!confirm('Hapus postingan terjadwal ini secara permanen?')) return;
  $.ajax({
    type: 'POST',
    url: `/api/posts/${encodeURIComponent(postId)}/delete`,
    success: function (res) {
      if (res.result === 'success') {
        $('#calendar-detail-modal').addClass('hidden');
        if (window.isScheduledPostsPage) load_scheduled_posts(1, false);
        if (window.isContentCalendarPage) load_calendar_posts();
      }
    },
    error: function (xhr) {
      handle_ajax_error(xhr, 'Gagal menghapus postingan.');
    }
  });
}

// --- Content Calendar Functions ---

function init_content_calendar_page() {
  const tzInfo = get_browser_timezone_info();
  let initialTz = window.sweeterUserTimezone || tzInfo.tzName || 'UTC';
  const $sel = $('#calendar-tz-select');
  if ($sel.length) {
    if (!$sel.find(`option[value="${initialTz}"]`).length) {
      $sel.append(`<option value="${escapeHtml(initialTz)}">${escapeHtml(initialTz)}</option>`);
    }
    $sel.val(initialTz);
  }
  window.calendarState.timezone = initialTz;
  $('#calendar-tz-active').text(`TZ: ${initialTz}`);
  load_calendar_posts();
}

function change_calendar_timezone(newTz) {
  window.calendarState.timezone = newTz || 'UTC';
  $('#calendar-tz-active').text(`TZ: ${window.calendarState.timezone}`);
  $.ajax({
    type: 'POST',
    url: '/api/account/timezone',
    contentType: 'application/json',
    data: JSON.stringify({ timezone: window.calendarState.timezone }),
  });
  load_calendar_posts();
}

function set_calendar_view(viewMode) {
  window.calendarState.view = (viewMode === 'week') ? 'week' : 'month';
  $('#cal-view-month')
    .toggleClass('bg-primary-container text-on-primary font-semibold', window.calendarState.view === 'month')
    .toggleClass('bg-transparent text-on-surface-variant', window.calendarState.view !== 'month');
  $('#cal-view-week')
    .toggleClass('bg-primary-container text-on-primary font-semibold', window.calendarState.view === 'week')
    .toggleClass('bg-transparent text-on-surface-variant', window.calendarState.view !== 'week');
  load_calendar_posts();
}

function navigate_calendar(delta) {
  const cur = new Date(window.calendarState.cursorDate.getTime());
  if (delta === 0) {
    window.calendarState.cursorDate = new Date();
  } else if (window.calendarState.view === 'week') {
    cur.setDate(cur.getDate() + (delta * 7));
    window.calendarState.cursorDate = cur;
  } else {
    cur.setDate(1);
    cur.setMonth(cur.getMonth() + delta);
    window.calendarState.cursorDate = cur;
  }
  load_calendar_posts();
}

function _cal_ymd(dtObj) {
  const pad = n => String(n).padStart(2, '0');
  return `${dtObj.getFullYear()}-${pad(dtObj.getMonth() + 1)}-${pad(dtObj.getDate())}`;
}

function load_calendar_posts() {
  $('#calendar-loading').removeClass('hidden');
  $('#calendar-error-banner').addClass('hidden');

  const d = window.calendarState.cursorDate;
  const statusFilter = $('#calendar-status-filter').val() || 'all';
  const tz = window.calendarState.timezone || 'UTC';
  let queryUrl = '';

  if (window.calendarState.view === 'week') {
    const day = d.getDay();
    const diffToMon = (day === 0 ? -6 : 1 - day);
    const mon = new Date(d.getFullYear(), d.getMonth(), d.getDate() + diffToMon);
    const sun = new Date(mon.getFullYear(), mon.getMonth(), mon.getDate() + 6);
    $('#calendar-period-title').text(`${_cal_ymd(mon)} – ${_cal_ymd(sun)}`);
    queryUrl = `/api/calendar/posts?week_start=${encodeURIComponent(_cal_ymd(mon))}&status=${encodeURIComponent(statusFilter)}&tz=${encodeURIComponent(tz)}`;
  } else {
    const ym = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`;
    $('#calendar-period-title').text(d.toLocaleDateString('id-ID', { month: 'long', year: 'numeric' }));
    queryUrl = `/api/calendar/posts?month=${encodeURIComponent(ym)}&status=${encodeURIComponent(statusFilter)}&tz=${encodeURIComponent(tz)}`;
  }

  $.ajax({
    type: 'GET',
    url: queryUrl,
    success: function (res) {
      if (res.result !== 'success') {
        $('#calendar-error-banner').text(res.msg || 'Gagal memuat data kalender.').removeClass('hidden');
        return;
      }
      const sum = res.summary || {};
      $('#cal-sum-scheduled').text(sum.scheduled || 0);
      $('#cal-sum-published').text(sum.published || 0);
      $('#cal-sum-failed').text(sum.failed || 0);
      $('#cal-sum-cancelled').text(sum.cancelled || 0);
      (res.items || []).forEach(it => {
        window.calendarState.cache[it._id] = it;
      });
      render_calendar_grid(res);
    },
    error: function (xhr) {
      if (xhr.status === 401) {
        window.location.href = '/login';
        return;
      }
      const msg = (xhr.responseJSON && xhr.responseJSON.msg) ? xhr.responseJSON.msg : 'Gagal memuat data kalender.';
      $('#calendar-error-banner').text(msg).removeClass('hidden');
    },
    complete: function () {
      $('#calendar-loading').addClass('hidden');
    }
  });
}

function _cal_pill_classes(status) {
  if (status === 'published') return 'bg-emerald-100 text-emerald-900 border-emerald-300';
  if (status === 'failed') return 'bg-error-container text-on-error-container border-error/40';
  if (status === 'cancelled') return 'bg-surface-container text-on-surface-variant border-outline-variant line-through';
  return 'bg-amber-100 text-amber-900 border-amber-300';
}

function render_calendar_grid(data) {
  const $grid = $('#calendar-grid-container');
  if (!$grid.length) return;
  const byDate = data.by_date || {};

  const startParts = (data.start || '').split('-').map(Number);
  const endParts = (data.end || '').split('-').map(Number);
  const startDt = new Date(startParts[0], startParts[1] - 1, startParts[2]);
  const endDt = new Date(endParts[0], endParts[1] - 1, endParts[2]);
  const todayStr = _cal_ymd(new Date());

  const dayHeaders = ['Sen', 'Sel', 'Rab', 'Kam', 'Jum', 'Sab', 'Min'];
  let cellsHtml = '';

  // Pad Monday-based leading blanks in month view
  const startDow = (startDt.getDay() === 0 ? 7 : startDt.getDay());
  if (window.calendarState.view === 'month') {
    for (let b = 1; b < startDow; b++) {
      cellsHtml += `<div class="hidden md:block min-h-[108px] rounded-xl bg-surface-container-low/40 border border-surface-container/50 p-2"></div>`;
    }
  }

  for (let cur = new Date(startDt.getTime()); cur <= endDt; cur.setDate(cur.getDate() + 1)) {
    const ymd = _cal_ymd(cur);
    const dayItems = byDate[ymd] || [];
    const isToday = ymd === todayStr;

    const pillsHtml = dayItems.map(it => {
      const snip = escapeHtml((it.comment || '(Gambar)').slice(0, 34));
      return `
        <button type="button" onclick="open_calendar_item_detail('${escapeHtml(it._id)}')"
                class="w-full text-left px-2 py-1 rounded-lg border text-[11px] leading-snug cursor-pointer truncate ${_cal_pill_classes(it.publication_status)} hover:opacity-85 transition-opacity">
          <strong>${escapeHtml(it.local_time || '--:--')}</strong> ${snip}
        </button>
      `;
    }).join('');

    cellsHtml += `
      <div class="min-h-[96px] md:min-h-[115px] rounded-xl p-2 border ${isToday ? 'border-primary-container bg-primary-fixed/15' : 'border-surface-container-high bg-surface-container-low/40'} flex flex-col gap-1">
        <div class="flex items-center justify-between">
          <span class="font-label-sm text-label-sm ${isToday ? 'text-primary font-bold' : 'text-on-surface-variant'}">${cur.getDate()}</span>
          ${dayItems.length ? `<span class="font-caption text-[10px] text-outline">${dayItems.length}</span>` : ''}
        </div>
        <div class="flex flex-col gap-1 overflow-y-auto max-h-[120px]">
          ${pillsHtml}
        </div>
      </div>
    `;
  }

  $grid.html(`
    <div class="hidden md:grid grid-cols-7 gap-2 mb-2 text-center font-label-sm text-label-sm text-on-surface-variant">
      ${dayHeaders.map(h => `<div>${h}</div>`).join('')}
    </div>
    <div class="grid grid-cols-1 md:grid-cols-7 gap-2">
      ${cellsHtml}
    </div>
  `);
}

function open_calendar_item_detail(postId) {
  const item = window.calendarState.cache[postId];
  if (!item) return;

  $('#cal-detail-badge').html(_scheduled_status_badge_html(item.publication_status));
  const timeStr = item.effective_local && item.effective_local.local_datetime
    ? `${item.effective_local.local_datetime} (${item.effective_local.timezone})`
    : (item.scheduled_at || item.date || '');
  $('#cal-detail-time').text(`Waktu: ${timeStr}`);
  $('#cal-detail-content').text(item.comment || '(Postingan gambar tanpa teks)');

  const $imgs = $('#cal-detail-images').empty();
  (item.images || []).forEach(img => {
    $imgs.append(`<img src="${escapeHtml(img.url || ('/uploads/posts/' + img.filename))}" class="w-full h-24 object-cover rounded-lg"/>`);
  });

  if (item.last_error) {
    $('#cal-detail-error').text(`Gagal: ${item.last_error}`).removeClass('hidden');
  } else {
    $('#cal-detail-error').addClass('hidden').text('');
  }

  const $act = $('#cal-detail-actions').empty();
  const eid = escapeHtml(item._id);
  if (item.publication_status === 'published') {
    $act.append(`<a href="/analytics/posts/${eid}" class="px-3.5 py-1.5 rounded-full bg-surface-container hover:bg-surface-container-high text-on-surface font-label-sm text-label-sm no-underline">Lihat Analitik</a>`);
    $act.append(`<a href="/post/${eid}" class="px-4 py-1.5 rounded-full bg-primary-container hover:bg-primary text-on-primary font-label-sm text-label-sm no-underline">Lihat Postingan</a>`);
  } else {
    $act.append(`<button type="button" onclick="open_edit_schedule_modal('${eid}')" class="px-3 py-1.5 rounded-full bg-surface-container hover:bg-surface-container-high text-on-surface font-label-sm text-label-sm border-0 cursor-pointer">Edit &amp; Reschedule</button>`);
    if (item.post_type !== 'poll') {
      $act.append(`<button type="button" onclick="return_scheduled_post_to_draft('${eid}')" class="px-3 py-1.5 rounded-full bg-surface-container hover:bg-surface-container-high text-on-surface font-label-sm text-label-sm border-0 cursor-pointer">Ke Draft</button>`);
    }
    if (item.publication_status === 'scheduled' || item.publication_status === 'failed') {
      $act.append(`<button type="button" onclick="cancel_scheduled_post('${eid}')" class="px-3 py-1.5 rounded-full bg-error-container/70 text-on-error-container font-label-sm text-label-sm border-0 cursor-pointer">Batalkan</button>`);
    }
    $act.append(`<button type="button" onclick="publish_scheduled_post_now('${eid}')" class="px-4 py-1.5 rounded-full bg-primary-container hover:bg-primary text-on-primary font-label-sm text-label-sm border-0 cursor-pointer">Publikasikan Sekarang</button>`);
  }

  $('#calendar-detail-modal').removeClass('hidden');
}

// ==========================================
// BOOKMARK COLLECTIONS & PICKER CONTROLLERS
// ==========================================

window.bookmarkCollectionsCache = [];
window.activeBookmarkCollectionId = '';
window.bookmarkPickerPostId = '';
window._bmSearchTimer = null;
window._colDetailSearchTimer = null;

function _ensure_bookmark_picker_modal_exists() {
  if ($('#bookmark-collections-picker-modal').length) return;
  const html = `
    <div id="bookmark-collections-picker-modal" class="hidden fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/50 backdrop-blur-sm">
      <div class="bg-surface-container-lowest rounded-2xl w-full max-w-md shadow-xl border border-outline-variant/30 p-space-lg max-h-[85vh] flex flex-col">
        <div class="flex items-center justify-between mb-space-sm">
          <h3 class="font-headline-sm text-[17px] font-bold text-primary m-0 flex items-center gap-1.5">
            <span class="material-symbols-outlined text-[20px]">collections_bookmark</span>
            <span>Simpan ke Koleksi</span>
          </h3>
          <button type="button" onclick="close_bookmark_collections_picker()" class="p-1 rounded-full hover:bg-surface-container text-on-surface-variant border-0 bg-transparent cursor-pointer">
            <span class="material-symbols-outlined text-[20px]">close</span>
          </button>
        </div>

        <div id="bm-picker-error" class="hidden mb-2 px-3 py-1.5 rounded-lg bg-error-container text-on-error-container font-caption text-caption"></div>

        <!-- Quick Create Inline Collection inside Picker -->
        <div class="flex items-center gap-1.5 mb-space-sm">
          <input id="bm-picker-quick-name" type="text" maxlength="80" placeholder="Buat koleksi baru..."
                 class="flex-1 bg-surface-container-low rounded-full px-3.5 py-1.5 font-body-sm text-body-sm text-on-surface border border-outline-variant/60 focus:outline-none focus:ring-1 focus:ring-primary-container"/>
          <button type="button" onclick="quick_create_collection_in_picker()"
                  class="px-3.5 py-1.5 rounded-full bg-secondary-container hover:bg-primary-fixed text-on-secondary-container font-label-sm text-label-sm border-0 cursor-pointer shrink-0">
            + Buat
          </button>
        </div>

        <div id="bm-picker-list" class="flex-1 overflow-y-auto flex flex-col gap-1.5 py-1">
          <p class="font-caption text-caption text-outline text-center py-4 m-0">Memuat koleksi…</p>
        </div>

        <div class="flex items-center justify-between gap-2 mt-space-md pt-space-sm border-t border-surface-container-high">
          <a href="/bookmarks" class="font-caption text-caption text-primary hover:underline no-underline">Kelola Bookmark</a>
          <div class="flex items-center gap-2">
            <button type="button" onclick="close_bookmark_collections_picker()" class="px-4 py-1.5 rounded-full bg-surface-container hover:bg-surface-container-high text-on-surface font-label-sm text-label-sm border-0 cursor-pointer">Tutup</button>
            <button type="button" id="bm-picker-save-btn" onclick="save_bookmark_collections_picker()" class="px-5 py-1.5 rounded-full bg-primary-container hover:bg-primary text-on-primary font-label-sm text-label-sm border-0 cursor-pointer shadow-sm">Simpan</button>
          </div>
        </div>
      </div>
    </div>
  `;
  $('body').append(html);
}

function open_bookmark_collections_picker(postId) {
  if (!postId) return;
  _ensure_bookmark_picker_modal_exists();
  window.bookmarkPickerPostId = postId;
  $('#bm-picker-error').addClass('hidden').text('');
  $('#bm-picker-quick-name').val('');
  $('#bm-picker-list').html('<p class="font-caption text-caption text-outline text-center py-4 m-0"><i class="fa fa-spinner fa-spin mr-1"></i> Memuat koleksi…</p>');
  $('#bookmark-collections-picker-modal').removeClass('hidden');

  $.ajax({
    type: 'GET',
    url: `/api/bookmark-collections?post_id=${encodeURIComponent(postId)}`,
    success: function (res) {
      if (res.result !== 'success') {
        $('#bm-picker-error').text(res.msg || 'Gagal memuat koleksi.').removeClass('hidden');
        return;
      }
      const cols = res.collections || [];
      window.bookmarkCollectionsCache = cols;
      render_bookmark_picker_items(cols);
    },
    error: function (xhr) {
      if (xhr.status === 401) {
        window.location.href = '/login';
        return;
      }
      const msg = (xhr.responseJSON && xhr.responseJSON.msg) ? xhr.responseJSON.msg : 'Gagal memuat koleksi.';
      $('#bm-picker-error').text(msg).removeClass('hidden');
    }
  });
}

function render_bookmark_picker_items(cols) {
  const $list = $('#bm-picker-list');
  if (!cols.length) {
    $list.html('<p class="font-caption text-caption text-on-surface-variant text-center py-4 m-0">Belum ada koleksi. Buat koleksi baru di atas untuk mengorganisir bookmark Anda.</p>');
    return;
  }
  $list.empty();
  cols.forEach(c => {
    const cid = escapeHtml(c._id);
    const checkedAttr = c.contains_post ? 'checked' : '';
    $list.append(`
      <label class="flex items-center justify-between gap-2 px-3 py-2 rounded-xl bg-surface-container-low hover:bg-surface-container cursor-pointer">
        <div class="flex items-center gap-2.5 min-w-0">
          <input type="checkbox" class="bm-picker-checkbox rounded text-primary" value="${cid}" ${checkedAttr}/>
          <div class="min-w-0">
            <div class="font-label-md text-label-md text-on-surface truncate">${escapeHtml(c.name)}</div>
            ${c.description ? `<div class="font-caption text-caption text-outline truncate">${escapeHtml(c.description)}</div>` : ''}
          </div>
        </div>
        <span class="px-2 py-0.5 rounded-full bg-surface-container-lowest text-on-surface-variant font-caption text-caption shrink-0">${c.post_count || 0}</span>
      </label>
    `);
  });
}

function close_bookmark_collections_picker() {
  $('#bookmark-collections-picker-modal').addClass('hidden');
}

function quick_create_collection_in_picker() {
  const name = ($('#bm-picker-quick-name').val() || '').trim();
  $('#bm-picker-error').addClass('hidden').text('');
  if (!name) {
    $('#bm-picker-error').text('Masukkan nama koleksi terlebih dahulu.').removeClass('hidden');
    return;
  }
  $.ajax({
    type: 'POST',
    url: '/api/bookmark-collections',
    contentType: 'application/json',
    data: JSON.stringify({ name: name }),
    success: function (res) {
      if (res.result === 'success' && res.collection) {
        $('#bm-picker-quick-name').val('');
        const newCol = { ...res.collection, contains_post: true };
        window.bookmarkCollectionsCache.unshift(newCol);
        render_bookmark_picker_items(window.bookmarkCollectionsCache);
        if (window.isBookmarksPage || window.isCollectionDetailPage) {
          load_bookmark_collections();
        }
      }
    },
    error: function (xhr) {
      const msg = (xhr.responseJSON && xhr.responseJSON.msg) ? xhr.responseJSON.msg : 'Gagal membuat koleksi.';
      $('#bm-picker-error').text(msg).removeClass('hidden');
    }
  });
}

function save_bookmark_collections_picker() {
  const postId = window.bookmarkPickerPostId;
  if (!postId) return;
  const selectedIds = [];
  $('#bm-picker-list .bm-picker-checkbox:checked').each(function () {
    selectedIds.push($(this).val());
  });

  const $btn = $('#bm-picker-save-btn');
  $btn.prop('disabled', true);
  $.ajax({
    type: 'PUT',
    url: `/api/bookmarks/${encodeURIComponent(postId)}/collections`,
    contentType: 'application/json',
    data: JSON.stringify({ collection_ids: selectedIds }),
    success: function (res) {
      if (res.result === 'success') {
        const $icon = $(`#bookmark-icon-${postId}`);
        const $btnBm = $(`#${postId} a[aria-label='bookmark']`);
        if (res.is_bookmarked) {
          $icon.removeClass('fa-bookmark-o').addClass('fa-bookmark text-primary');
          $btnBm.addClass('text-primary font-bold has-text-primary');
        }
        const $colBtn = $(`#bookmark-col-btn-${postId}`);
        if ($colBtn.length) {
          $colBtn.toggleClass('text-primary font-bold has-text-primary', selectedIds.length > 0);
        }
        if (window.postsCache && window.postsCache[postId]) {
          window.postsCache[postId].bookmark_collection_ids = res.collection_ids || selectedIds;
          window.postsCache[postId].is_bookmarked = Boolean(res.is_bookmarked);
        }
        close_bookmark_collections_picker();
        if (window.isBookmarksPage) {
          load_bookmark_collections();
          if (window.activeBookmarkCollectionId) load_bookmarks('', false);
        }
        if (window.isCollectionDetailPage) {
          load_bookmark_collections();
          load_collection_detail_posts('', false);
        }
      } else {
        $('#bm-picker-error').text(res.msg || 'Gagal menyimpan koleksi.').removeClass('hidden');
      }
    },
    error: function (xhr) {
      const msg = (xhr.responseJSON && xhr.responseJSON.msg) ? xhr.responseJSON.msg : 'Gagal menyimpan koleksi.';
      $('#bm-picker-error').text(msg).removeClass('hidden');
    },
    complete: function () {
      $btn.prop('disabled', false);
    }
  });
}

function load_bookmark_collections() {
  const sortVal = $('#bookmarks-collections-sort').val() || 'created_desc';
  $.ajax({
    type: 'GET',
    url: `/api/bookmark-collections?sort=${encodeURIComponent(sortVal)}`,
    success: function (res) {
      if (res.result !== 'success') return;
      const cols = res.collections || [];
      window.bookmarkCollectionsCache = cols;
      render_bookmark_collections_ui(cols);
    }
  });
}

function render_bookmark_collections_ui(cols) {
  const $pills = $('#bookmarks-collections-pills');
  if ($pills.length) {
    $pills.empty();
    const isAllActive = !window.activeBookmarkCollectionId;
    $pills.append(`
      <button type="button" data-collection-id="" onclick="select_bookmarks_view('')"
              class="bm-col-pill px-3 py-1 rounded-full ${isAllActive ? 'bg-secondary-container text-on-secondary-container font-semibold' : 'bg-surface-container text-on-surface-variant'} font-label-sm text-label-sm border-0 cursor-pointer whitespace-nowrap">
        Semua Bookmark
      </button>
    `);
    cols.forEach(c => {
      const cid = escapeHtml(c._id);
      const active = window.activeBookmarkCollectionId === c._id;
      $pills.append(`
        <button type="button" data-collection-id="${cid}" onclick="select_bookmarks_view('${cid}')"
                class="bm-col-pill px-3 py-1 rounded-full ${active ? 'bg-secondary-container text-on-secondary-container font-semibold' : 'bg-surface-container text-on-surface-variant'} font-label-sm text-label-sm border-0 cursor-pointer whitespace-nowrap">
          ${escapeHtml(c.name)} (${c.post_count || 0})
        </button>
      `);
    });
  }

  const $side = $('#bookmarks-collections-sidebar');
  if ($side.length) {
    $side.empty();
    if (!cols.length) {
      $side.html('<p class="font-caption text-caption text-on-surface-variant m-0">Belum ada koleksi. Klik + untuk membuat.</p>');
      return;
    }
    cols.forEach(c => {
      const cid = escapeHtml(c._id);
      const isCur = (window.activeBookmarkCollectionId === c._id) || (window.activeCollectionDetailId === c._id);
      $side.append(`
        <div class="flex items-center justify-between gap-2 px-2.5 py-2 rounded-xl ${isCur ? 'bg-secondary-container text-on-secondary-container font-semibold' : 'bg-surface-container-low hover:bg-surface-container'} transition-colors">
          <a href="/bookmarks/collections/${cid}" class="flex items-center gap-2 min-w-0 flex-1 no-underline text-inherit">
            <span class="material-symbols-outlined text-[18px] text-primary shrink-0">folder</span>
            <span class="font-label-sm text-label-sm truncate">${escapeHtml(c.name)}</span>
          </a>
          <span class="px-2 py-0.5 rounded-full bg-surface-container-lowest text-on-surface-variant font-caption text-caption shrink-0">${c.post_count || 0}</span>
        </div>
      `);
    });
  }
}

function select_bookmarks_view(collectionId) {
  window.activeBookmarkCollectionId = collectionId || '';
  window.bookmarksNextCursor = null;
  window.bookmarksHasMore = false;
  render_bookmark_collections_ui(window.bookmarkCollectionsCache || []);

  const $banner = $('#active-collection-banner');
  if (window.activeBookmarkCollectionId) {
    const col = (window.bookmarkCollectionsCache || []).find(c => c._id === window.activeBookmarkCollectionId);
    if (col) {
      $('#active-col-title').text(col.name);
      $('#active-col-count').text(`${col.post_count || 0} post`);
      $('#active-col-desc').text(col.description || '').toggleClass('hidden', !col.description);
      $('#active-col-detail-link').attr('href', `/bookmarks/collections/${encodeURIComponent(col._id)}`);
      $('#active-col-edit-btn').off('click').on('click', () => open_bookmark_collection_modal(col._id));
      $('#active-col-delete-btn').off('click').on('click', () => open_delete_collection_modal(col._id, col.name));
      $banner.removeClass('hidden');
    }
  } else {
    $banner.addClass('hidden');
  }
  load_bookmarks('', false);
}

function debounced_search_bookmarks() {
  clearTimeout(window._bmSearchTimer);
  window._bmSearchTimer = setTimeout(() => load_bookmarks('', false), 300);
}

function open_bookmark_collection_modal(editColId = '') {
  $('#bm-col-modal-error').addClass('hidden').text('');
  $('#bm-col-edit-id').val(editColId || '');
  if (editColId) {
    const existing = (window.bookmarkCollectionsCache || []).find(c => c._id === editColId);
    $('#bm-col-modal-title').text('Edit Koleksi Bookmark');
    $('#bm-col-name-input').val(existing ? existing.name : ($('#collection-detail-name').text() || '').trim());
    $('#bm-col-desc-input').val(existing ? existing.description : ($('#collection-detail-desc').text() || '').trim());
  } else {
    $('#bm-col-modal-title').text('Buat Koleksi Bookmark');
    $('#bm-col-name-input').val('');
    $('#bm-col-desc-input').val('');
  }
  $('#bookmark-collection-modal').removeClass('hidden');
  $('#bm-col-name-input').focus();
}

function close_bookmark_collection_modal() {
  $('#bookmark-collection-modal').addClass('hidden');
}

function submit_bookmark_collection_modal() {
  const editId = ($('#bm-col-edit-id').val() || '').trim();
  const name = ($('#bm-col-name-input').val() || '').trim();
  const description = ($('#bm-col-desc-input').val() || '').trim();

  $('#bm-col-modal-error').addClass('hidden').text('');
  if (!name) {
    $('#bm-col-modal-error').text('Nama koleksi wajib diisi.').removeClass('hidden');
    return;
  }

  const $btn = $('#bm-col-save-btn');
  $btn.prop('disabled', true);
  $.ajax({
    type: editId ? 'PUT' : 'POST',
    url: editId ? `/api/bookmark-collections/${encodeURIComponent(editId)}` : '/api/bookmark-collections',
    contentType: 'application/json',
    data: JSON.stringify({ name: name, description: description }),
    success: function (res) {
      if (res.result === 'success' && res.collection) {
        close_bookmark_collection_modal();
        load_bookmark_collections();
        if (window.isCollectionDetailPage && editId === window.activeCollectionDetailId) {
          $('#collection-detail-name').text(res.collection.name);
          $('#collection-detail-desc').text(res.collection.description || '').toggleClass('hidden', !res.collection.description);
        }
        if (window.isBookmarksPage && editId === window.activeBookmarkCollectionId) {
          $('#active-col-title').text(res.collection.name);
          $('#active-col-desc').text(res.collection.description || '').toggleClass('hidden', !res.collection.description);
        }
      } else {
        $('#bm-col-modal-error').text(res.msg || 'Gagal menyimpan koleksi.').removeClass('hidden');
      }
    },
    error: function (xhr) {
      const msg = (xhr.responseJSON && xhr.responseJSON.msg) ? xhr.responseJSON.msg : 'Gagal menyimpan koleksi.';
      $('#bm-col-modal-error').text(msg).removeClass('hidden');
    },
    complete: function () {
      $btn.prop('disabled', false);
    }
  });
}

function open_delete_collection_modal(colId, colName) {
  $('#delete-col-id').val(colId || '');
  $('#delete-col-confirm-text').text(`Koleksi "${colName || ''}" akan dihapus. Postingan asli dan daftar Bookmark utama Anda tidak akan terhapus.`);
  $('#delete-collection-modal').removeClass('hidden');
}

function confirm_delete_bookmark_collection() {
  const colId = ($('#delete-col-id').val() || '').trim();
  if (!colId) return;
  const $btn = $('#btn-confirm-delete-col');
  $btn.prop('disabled', true);
  $.ajax({
    type: 'DELETE',
    url: `/api/bookmark-collections/${encodeURIComponent(colId)}`,
    success: function (res) {
      $('#delete-collection-modal').addClass('hidden');
      if (res.result === 'success') {
        if (window.isCollectionDetailPage && colId === window.activeCollectionDetailId) {
          window.location.href = '/bookmarks';
          return;
        }
        if (window.activeBookmarkCollectionId === colId) {
          window.activeBookmarkCollectionId = '';
          $('#active-collection-banner').addClass('hidden');
        }
        load_bookmark_collections();
        if (window.isBookmarksPage) load_bookmarks('', false);
      }
    },
    error: function (xhr) {
      handle_ajax_error(xhr, 'Gagal menghapus koleksi.');
    },
    complete: function () {
      $btn.prop('disabled', false);
    }
  });
}

function debounced_search_collection_detail() {
  clearTimeout(window._colDetailSearchTimer);
  window._colDetailSearchTimer = setTimeout(() => load_collection_detail_posts('', false), 300);
}

function load_collection_detail_posts(cursor = '', append = false) {
  const colId = window.activeCollectionDetailId;
  if (!colId || window.bookmarksLoading) return;
  window.bookmarksLoading = true;

  const isStitch = $('body').hasClass('bg-background');
  const sortMode = $('#collection-posts-sort').val() || 'newest';
  const q = ($('#collection-posts-search').val() || '').trim();

  if (append) {
    $('#feed-loading').removeClass('hidden');
  } else {
    $('#load-more-container').addClass('hidden');
    $('#post-box').html('<div class="text-center text-on-surface-variant py-8 font-body-sm"><i class="fa fa-spinner fa-spin text-xl text-primary mr-2"></i> Memuat isi koleksi…</div>');
  }

  let url = `/api/bookmark-collections/${encodeURIComponent(colId)}/posts?limit=20&sort=${encodeURIComponent(sortMode)}`;
  if (cursor) url += `&cursor=${encodeURIComponent(cursor)}`;
  if (q) url += `&q=${encodeURIComponent(q)}`;

  $.ajax({
    type: 'GET',
    url: url,
    success: function (res) {
      if (res.result !== 'success') {
        handle_ajax_error(null, res.msg || 'Gagal memuat isi koleksi.');
        return;
      }
      if (res.collection) {
        $('#collection-detail-count').text(res.collection.post_count || 0);
      }
      const posts = res.posts || [];
      window.bookmarksNextCursor = res.next_cursor;
      window.bookmarksHasMore = Boolean(res.has_more);

      if (!append) $('#post-box').empty();
      if (!posts.length && !append) {
        $('#post-box').html(`
          <div class="text-center py-12 px-6 bg-surface-container-lowest rounded-xl shadow-sm my-2">
            <span class="material-symbols-outlined text-[44px] text-outline-variant mb-2 block mx-auto">folder_open</span>
            <h3 class="font-headline-sm text-[17px] font-bold text-on-surface mb-1">Koleksi masih kosong</h3>
            <p class="font-body-sm text-secondary max-w-sm mx-auto mb-4">Tambahkan postingan ke koleksi ini menggunakan tombol folder pada kartu postingan.</p>
            <a href="/bookmarks" class="inline-block px-5 py-2 rounded-full bg-primary-container text-on-primary font-label-md text-label-md no-underline">Lihat Semua Bookmark</a>
          </div>
        `);
        $('#load-more-container').addClass('hidden');
        return;
      }

      posts.forEach(p => {
        const $card = $(render_post_card(p, isStitch));
        $card.append(`
          <div class="px-space-md pb-space-xs flex justify-end">
            <button type="button" onclick="remove_post_from_active_collection('${escapeHtml(colId)}', '${escapeHtml(p._id)}')"
                    class="font-caption text-caption text-on-surface-variant hover:text-error border-0 bg-transparent cursor-pointer flex items-center gap-1">
              <span class="material-symbols-outlined text-[15px]">folder_off</span>
              <span>Hapus dari Koleksi</span>
            </button>
          </div>
        `);
        $('#post-box').append($card);
      });
      $('#load-more-container').toggleClass('hidden', !window.bookmarksHasMore);
    },
    error: function (xhr) {
      handle_ajax_error(xhr, 'Gagal memuat isi koleksi.');
    },
    complete: function () {
      window.bookmarksLoading = false;
      $('#feed-loading').addClass('hidden');
    }
  });
}

function remove_post_from_active_collection(colId, postId) {
  $.ajax({
    type: 'DELETE',
    url: `/api/bookmark-collections/${encodeURIComponent(colId)}/posts/${encodeURIComponent(postId)}`,
    success: function (res) {
      if (res.result === 'success') {
        $('#collection-detail-count').text(res.post_count || 0);
        load_bookmark_collections();
        load_collection_detail_posts('', false);
      }
    },
    error: function (xhr) {
      handle_ajax_error(xhr, 'Gagal menghapus postingan dari koleksi.');
    }
  });
}

// ==========================================
// FEED PERSONALIZATION, FEEDBACK & CONTROLS
// ==========================================

window.hiddenPostRestoreCache = {};

function toggle_feed_feedback(postId, feedbackType) {
  if (!postId) return;
  const cached = window.postsCache ? window.postsCache[postId] : null;
  if (cached && cached.feed_feedback === feedbackType) {
    undo_feed_feedback(postId);
    return;
  }
  submit_feed_feedback(postId, feedbackType);
}

function submit_feed_feedback(postId, feedbackType) {
  if (!postId || !feedbackType) return;
  $.ajax({
    type: 'POST',
    url: `/api/feed/posts/${encodeURIComponent(postId)}/feedback`,
    contentType: 'application/json',
    data: JSON.stringify({ feedback_type: feedbackType }),
    success: function (res) {
      if (res.result !== 'success') return;
      if (window.postsCache && window.postsCache[postId]) {
        window.postsCache[postId].feed_feedback = feedbackType;
      }
      if (feedbackType === 'hide') {
        const $card = $(`#${postId}`);
        if ($card.length) {
          window.hiddenPostRestoreCache[postId] = $card.prop('outerHTML');
          $card.replaceWith(`
            <div id="hidden-placeholder-${escapeHtml(postId)}" class="bg-surface-container-lowest rounded-xl p-space-md shadow-sm border border-outline-variant/30 mb-space-md flex items-center justify-between gap-3 flex-wrap">
              <div class="flex items-center gap-2 text-on-surface-variant font-body-sm text-body-sm">
                <span class="material-symbols-outlined text-[18px]">visibility_off</span>
                <span>Postingan disembunyikan dari feed Anda.</span>
              </div>
              <div class="flex items-center gap-2">
                <a href="/settings?tab=tab-feed" class="font-caption text-caption text-primary hover:underline no-underline">Pengaturan Feed</a>
                <button type="button" onclick="undo_feed_feedback('${escapeHtml(postId)}')" class="px-3.5 py-1 rounded-full bg-secondary-container hover:bg-primary-fixed text-on-secondary-container font-label-sm text-label-sm border-0 cursor-pointer">Urungkan</button>
              </div>
            </div>
          `);
        }
      } else {
        $(`#fb-more-${postId}`).toggleClass('text-primary font-bold', feedbackType === 'more_like_this').toggleClass('text-on-surface-variant', feedbackType !== 'more_like_this');
        $(`#fb-less-${postId}`).toggleClass('text-error font-bold', feedbackType === 'not_interested').toggleClass('text-on-surface-variant', feedbackType !== 'not_interested');
      }
    },
    error: function (xhr) {
      handle_ajax_error(xhr, 'Gagal menyimpan feedback feed.');
    }
  });
}

function undo_feed_feedback(postId) {
  if (!postId) return;
  $.ajax({
    type: 'DELETE',
    url: `/api/feed/posts/${encodeURIComponent(postId)}/feedback`,
    success: function (res) {
      if (res.result !== 'success') return;
      if (window.postsCache && window.postsCache[postId]) {
        window.postsCache[postId].feed_feedback = null;
      }
      const $placeholder = $(`#hidden-placeholder-${postId}`);
      if ($placeholder.length) {
        if (window.hiddenPostRestoreCache[postId]) {
          $placeholder.replaceWith(window.hiddenPostRestoreCache[postId]);
          delete window.hiddenPostRestoreCache[postId];
        } else {
          $placeholder.remove();
        }
      }
      $(`#fb-more-${postId}`).removeClass('text-primary font-bold').addClass('text-on-surface-variant');
      $(`#fb-less-${postId}`).removeClass('text-error font-bold').addClass('text-on-surface-variant');
    },
    error: function (xhr) {
      handle_ajax_error(xhr, 'Gagal membatalkan feedback.');
    }
  });
}

function _parse_csv_list(rawVal) {
  return String(rawVal || '').split(',').map(x => x.trim()).filter(Boolean);
}

function load_feed_preferences_ui() {
  if (!$('#form-feed-preferences').length) return;
  $.ajax({
    type: 'GET',
    url: '/api/feed/preferences',
    success: function (res) {
      if (res.result === 'success' && res.preferences) {
        const p = res.preferences;
        $('#select-default-feed-mode').val(p.feed_mode || 'following');
        $('#input-preferred-topics').val((p.preferred_topics || []).join(', '));
        $('#input-muted-topics').val((p.muted_topics || []).join(', '));
        $('#input-muted-keywords').val((p.muted_keywords || []).join(', '));
        $('#input-reduced-accounts').val((p.reduced_accounts || []).map(u => '@' + u).join(', '));
      }
    }
  });
}

function reset_feed_preferences_ui() {
  if (!confirm('Reset seluruh preferensi topik, kata kunci tersembunyi, dan mode feed ke pengaturan awal?')) return;
  $.ajax({
    type: 'POST',
    url: '/api/feed/preferences/reset',
    contentType: 'application/json',
    data: JSON.stringify({ clear_feedback: true }),
    success: function (res) {
      if (res.result === 'success') {
        load_feed_preferences_ui();
        load_hidden_feed_posts_ui();
        if (typeof show_alert === 'function') show_alert(res.msg || 'Preferensi feed direset.', false);
      }
    },
    error: function (xhr) {
      const msg = (xhr.responseJSON && xhr.responseJSON.msg) ? xhr.responseJSON.msg : 'Gagal mereset preferensi feed.';
      if (typeof show_alert === 'function') show_alert(msg, true);
    }
  });
}

function load_hidden_feed_posts_ui() {
  const $list = $('#hidden-posts-list');
  if (!$list.length) return;
  $.ajax({
    type: 'GET',
    url: '/api/feed/hidden-posts',
    success: function (res) {
      if (res.result !== 'success') return;
      const items = res.hidden_posts || [];
      $list.empty();
      if (!items.length) {
        $list.html('<p class="font-body-sm text-secondary m-0">Tidak ada postingan yang disembunyikan.</p>');
        return;
      }
      items.forEach(it => {
        const pid = escapeHtml(it.post_id);
        $list.append(`
          <div class="flex items-center justify-between gap-3 p-3 rounded-xl bg-surface-container-low" id="hidden-item-row-${pid}">
            <div class="min-w-0">
              <div class="font-label-sm text-label-sm text-primary font-semibold">@${escapeHtml(it.author || '-')}</div>
              <div class="font-body-sm text-body-sm text-on-surface truncate">${escapeHtml(it.snippet || '(Tanpa teks)')}</div>
            </div>
            <button type="button" onclick="restore_hidden_feed_post_ui('${pid}')"
                    class="px-3.5 py-1.5 rounded-full bg-secondary-container hover:bg-primary-fixed text-on-secondary-container font-label-sm text-label-sm border-0 cursor-pointer shrink-0">
              Tampilkan Kembali
            </button>
          </div>
        `);
      });
    }
  });
}

function restore_hidden_feed_post_ui(postId) {
  $.ajax({
    type: 'DELETE',
    url: `/api/feed/hidden-posts/${encodeURIComponent(postId)}`,
    success: function (res) {
      if (res.result === 'success') {
        $(`#hidden-item-row-${postId}`).fadeOut(200, function () {
          $(this).remove();
          if ($('#hidden-posts-list > div').length === 0) {
            $('#hidden-posts-list').html('<p class="font-body-sm text-secondary m-0">Tidak ada postingan yang disembunyikan.</p>');
          }
        });
      }
    }
  });
}

$(document).ready(function () {
  const $formFeed = $('#form-feed-preferences');
  if ($formFeed.length) {
    $formFeed.on('submit', function (e) {
      e.preventDefault();
      const payload = {
        feed_mode: $('#select-default-feed-mode').val() || 'following',
        preferred_topics: _parse_csv_list($('#input-preferred-topics').val()),
        muted_topics: _parse_csv_list($('#input-muted-topics').val()),
        muted_keywords: _parse_csv_list($('#input-muted-keywords').val()),
        reduced_accounts: _parse_csv_list($('#input-reduced-accounts').val()),
      };
      const $btn = $('#btn-save-feed-prefs');
      $btn.prop('disabled', true);
      $.ajax({
        type: 'PUT',
        url: '/api/feed/preferences',
        contentType: 'application/json',
        data: JSON.stringify(payload),
        success: function (res) {
          if (res.result === 'success') {
            if (typeof show_alert === 'function') show_alert(res.msg || 'Preferensi feed disimpan.', false);
          } else {
            if (typeof show_alert === 'function') show_alert(res.msg || 'Gagal menyimpan preferensi.', true);
          }
        },
        error: function (xhr) {
          const msg = (xhr.responseJSON && xhr.responseJSON.msg) ? xhr.responseJSON.msg : 'Gagal menyimpan preferensi.';
          if (typeof show_alert === 'function') show_alert(msg, true);
        },
        complete: function () {
          $btn.prop('disabled', false);
        }
      });
    });
  }
});
