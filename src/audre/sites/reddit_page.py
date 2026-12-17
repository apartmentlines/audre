"""Read scoped Reddit source markup through the shared browser facade."""

from __future__ import annotations


class RedditPage:
    """Read source fields separately from voting, moderation and account interface text."""

    snapshot: str = """() => {
        const posts = [...document.querySelectorAll('shreddit-post')];
        const comments = [...document.querySelectorAll('shreddit-comment')];
        if (posts.length > 2000 || comments.length > 20000)
            throw new Error('Reddit page exceeds the parsing budget');
        const own = (e, selector, tag) => [...e.querySelectorAll(selector)]
            .find(c => c.closest(tag) === e);
        const sourcePost = e => {
            const tree = e.closest('shreddit-comment-tree');
            const explicit = e.getAttribute('postid') ?? tree?.getAttribute('post-id');
            if (explicit) return explicit;
            const permalink = tree?.getAttribute('permalink');
            if (!permalink) return null;
            const locationOf = value => {
                try {
                    const url = new URL(value, location.href);
                    return url.origin === location.origin ? url.pathname.toLowerCase().replace(/\\/$/, '') : null;
                } catch { return null; }
            };
            const path = locationOf(permalink);
            return posts.find(p=>path && locationOf(p.getAttribute('permalink')) === path)?.id ?? null;
        };
        const unavailable = e => {
            if (e.hasAttribute('is-comment-deleted') &&
                e.getAttribute('is-comment-deleted') !== 'false') return 'deleted';
            const removed = [...e.querySelectorAll('p')].some(c=>
                c.closest('shreddit-comment') === e &&
                !c.closest('[slot="comment"],[slot="commentMeta"]') &&
                c.getClientRects().length > 0 && getComputedStyle(c).visibility !== 'hidden' &&
                ['Comment removed by moderator', 'Comment removed by Reddit',
                    'This comment was removed because it violated Reddit Rule 8 on automated accounts.'
                ].includes(c.textContent.replace(/\\s+/g, ' ').trim()));
            return removed ? 'removed' : null;
        };
        const data = {
            posts: posts.map(e => ({
                id:e.getAttribute('id'), subreddit:e.getAttribute('subreddit-prefixed-name'),
                url:e.getAttribute('permalink'), title:e.getAttribute('post-title'),
                body:own(e, 'div[slot="text-body"]', 'shreddit-post')?.innerText.trim() ?? null,
                posted:e.getAttribute('created-timestamp'), author:e.getAttribute('author')
            })),
            comments: comments.map(e => ({
                id:e.getAttribute('thingid'), post:sourcePost(e),
                parent:e.getAttribute('parentid') ??
                    e.parentElement.closest('shreddit-comment')?.getAttribute('thingid') ?? null,
                parent_url:e.getAttribute('parent-permalink'),
                depth:e.hasAttribute('depth') ? Number(e.getAttribute('depth')) : null,
                url:e.getAttribute('permalink'),
                body:own(e, '[slot="comment"]', 'shreddit-comment')?.innerText.trim() ?? null,
                posted:e.getAttribute('created'), author:e.getAttribute('author'),
                unavailable:unavailable(e)
            })),
            continuations:[...document.querySelectorAll('a[slot="more-comments-permalink"]')]
                .filter(e=>e.getClientRects().length > 0)
                .map(e=>e.href)
        };
        if (JSON.stringify(data).length > 16777216)
            throw new Error('Reddit page exceeds the parsing budget');
        return data;
    }"""
    unavailable: str = """() => {
        if (document.querySelector('shreddit-post')) return false;
        const text = document.body.innerText.toLowerCase();
        return ['this community is private', 'this community has been banned',
            'this community has been restricted', 'page not found',
            'you\u2019ve been blocked by network security'].some(x=>text.includes(x));
    }"""
