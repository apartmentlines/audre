"""Inspect scoped discussion controls and wait for source content to settle."""

from __future__ import annotations

import hashlib
import json

from playwright.sync_api import TimeoutError as BrowserTimeout
from pydantic import Field

from audre.domain.contracts import Contract
from audre.domain.errors import AudreError
from audre.domain.interfaces import CollectionBrowserOperations
from audre.sites.discussion import DiscussionControl
from audre.sites.traversal import TargetDeadline


class DiscussionDOMState(Contract):
    """Report actionable source controls without retaining private discussion text."""

    controls: list[DiscussionControl] = Field(default_factory=list)
    continuations: list[str] = Field(default_factory=list)
    busy: bool
    collapsed: int
    signature: str


class DiscussionDOM:
    """Walk scoped light/shadow DOM with finite parsing and settling budgets."""

    expansion_pattern: str = (
        r"^(?:(?:View|Load|Show|See) (?:[0-9]+ |more |previous )*"
        + r"(?:comments?|repl(?:y|ies))|[0-9]+ repl(?:y|ies)|More replies|"
        + r"Expand comment|Read more|See more|Show more)$"
    )

    inspector: str = """() => {
        const visible = e => e.getClientRects().length > 0 &&
            getComputedStyle(e).visibility !== 'hidden' &&
            getComputedStyle(e).display !== 'none';
        const roots = (ROOTS).filter(visible);
        if (!roots.length) throw new Error('Discussion surface is missing');
        const pattern = new RegExp(PATTERN, 'i');
        const parent = e => e.parentElement || e.getRootNode().host || null;
        const selector = e => {
            const parts = [];
            while (e && e.nodeType === Node.ELEMENT_NODE) {
                const container = e.parentElement || e.getRootNode();
                const siblings = [...container.children].filter(c=>c.tagName === e.tagName);
                parts.unshift(e.tagName.toLowerCase() + ':nth-of-type(' +
                    (siblings.indexOf(e) + 1) + ')');
                if (e.parentElement) {
                    e = e.parentElement;
                    if (e) parts.unshift(' > ');
                } else {
                    e = e.getRootNode().host;
                    if (e) parts.unshift(' ');
                }
            }
            return parts.join('');
        };
        const commentIDs = links => [...new Set(links.map(link=>{
            const url = new URL(link.href, location.href);
            return url.searchParams.get('reply_comment_id') || url.searchParams.get('comment_id');
        }).filter(Boolean))];
        const ownLinks = article => [...article.querySelectorAll('a[href]')]
            .filter(a=>a.closest('[role="article"]') === article);
        const replyOwner = (container, identities) => {
            const wrapper = parent(container);
            if (!wrapper || roots.includes(wrapper)) return null;
            const articles = [...wrapper.querySelectorAll('[role="article"]')];
            if (wrapper.matches('[role="article"]')) articles.unshift(wrapper);
            const links = articles.filter(article=>!container.contains(article)).flatMap(ownLinks);
            const owners = commentIDs(links);
            if (owners.length !== 1 || identities.includes(owners[0])) return null;
            const sources = elements => elements.map(a=>new URL(a.href, location.href))
                .filter(url=>url.searchParams.has('comment_id') || url.searchParams.has('reply_comment_id'));
            const replies = sources([...container.querySelectorAll('[role="article"]')].flatMap(ownLinks));
            if (!replies.length || replies.some(url=>!url.searchParams.get('comment_id') ||
                !url.searchParams.get('reply_comment_id'))) return null;
            const root = replies[0].searchParams.get('comment_id');
            if (replies.some(url=>url.searchParams.get('comment_id') !== root) ||
                sources(links).some(url=>url.searchParams.get('comment_id') !== root)) return null;
            return owners[0];
        };
        const source = e => {
            const replyControl = /repl(?:y|ies)/i.test(e.innerText || e.textContent);
            let current = e;
            while (current) {
                if (current.hasAttribute('thingid')) return current.getAttribute('thingid');
                if (current.matches('shreddit-post[id]')) return current.getAttribute('id');
                if (current.getAttribute('role') === 'article') {
                    const ids = commentIDs(ownLinks(current));
                    if (ids.length > 1) throw new Error('Ambiguous comment control identity');
                    if (ids.length) return ids[0];
                } else if (replyControl && !roots.includes(current)) {
                    const ids = commentIDs([...current.querySelectorAll('[role="article"] a[href]')]);
                    if (ids.length) {
                        const owner = replyOwner(current, ids);
                        if (owner) return owner;
                        if (ids.length > 1) throw new Error('Ambiguous reply control identity');
                        return ids[0];
                    }
                }
                if (roots.includes(current)) break;
                current = parent(current);
            }
            return 'post';
        };
        const controls = [], continuations = [], signatures = [];
        const pending = [...roots].reverse(), visited = new Set();
        let busy = roots.some(e=>e.closest('[aria-busy="true"]') !== null), collapsed = 0, bytes = 0;
        while (pending.length) {
            const e = pending.pop();
            if (visited.has(e)) continue;
            visited.add(e);
            if (visited.size > 200000) throw new Error('Discussion DOM exceeds parsing budget');
            pending.push(...[...e.children].reverse());
            if (e.shadowRoot) pending.push(...[...e.shadowRoot.children].reverse());
            if (e.matches('script,style')) continue;
            const text = [...e.childNodes].filter(n=>n.nodeType === Node.TEXT_NODE)
                .map(n=>n.textContent).join('');
            bytes += text.length;
            if (bytes > 16777216) throw new Error('Discussion text exceeds parsing budget');
            signatures.push(text);
            if (!visible(e)) continue;
            if (e.matches('[aria-busy="true"], [role="progressbar"]')) busy = true;
            if (e.matches('shreddit-comment[collapsed],shreddit-comment[is-collapsed]') &&
                !e.querySelector(':scope > details[open]')) collapsed++;
            if (e.matches('shreddit-comment > details:not([open]) > summary')) {
                controls.push({token:source(e) + ':expand comment', selector:selector(e)});
                continue;
            }
            if (e.matches('a[slot="more-comments-permalink"]')) {
                continuations.push(e.href);
                continue;
            }
            if (!e.matches('button,[role="button"]')) continue;
            const label = (e.innerText || e.getAttribute('aria-label') || e.textContent).trim();
            if (!pattern.test(label)) continue;
            controls.push({token:source(e) + ':' + label.toLowerCase(), selector:selector(e)});
        }
        const content = signatures.join('|');
        let hash = 2166136261;
        for (let n=0; n<content.length; n++) hash = Math.imul(hash ^ content.charCodeAt(n), 16777619);
        return {controls, continuations, busy, collapsed,
            signature:JSON.stringify([hash, controls.map(c=>c.token), continuations, collapsed, busy])};
    }"""

    def __init__(
        self,
        browser: CollectionBrowserOperations,
        roots: str,
        deadline: TargetDeadline,
        *,
        pattern: str | None = None,
    ) -> None:
        self.browser: CollectionBrowserOperations = browser
        self.deadline: TargetDeadline = deadline
        self.expression: str = self.inspector.replace("ROOTS", roots).replace(
            "PATTERN", json.dumps(pattern or self.expansion_pattern)
        )

    def read(self) -> DiscussionDOMState:
        """Require a quiet source surface and no positive active-loading indicator."""
        timeout = self.deadline.timeout_ms()
        wait = """async () => {
            const read = INSPECT;
            const started = performance.now();
            let previous = null, stable = performance.now();
            while (performance.now() - started < LIMIT) {
                const state = read();
                if (state.busy || document.readyState === 'loading' || state.signature !== previous) {
                    stable = performance.now(); previous = state.signature;
                } else if (performance.now() - stable >= 500) return true;
                await new Promise(resolve=>setTimeout(resolve, 100));
            }
            return false;
        }""".replace("INSPECT", self.expression).replace("LIMIT", str(timeout))
        if self.browser.evaluate(wait, timeout_ms=timeout) is not True:
            raise BrowserTimeout("Discussion content did not settle before the operation deadline")
        self.deadline.check()
        return DiscussionDOMState.model_validate(self.browser.evaluate(self.expression))

    def resolve(self, token: str) -> str | None:
        """Rebind the selected source control after a pacing break without choosing a neighbor."""
        self.deadline.check()
        state = DiscussionDOMState.model_validate(
            self.browser.evaluate(self.expression, timeout_ms=self.deadline.timeout_ms())
        )
        self.deadline.check()
        matches = [control.selector for control in state.controls if control.token == token]
        if len(matches) > 1:
            raise AudreError("Discussion control has an ambiguous source identity")
        return matches[0] if matches and not state.busy else None

    @staticmethod
    def fingerprint(value: object) -> str:
        """Use observed content changes for progress without exposing source text in diagnostics."""
        return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()
