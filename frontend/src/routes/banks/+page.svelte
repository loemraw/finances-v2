<script lang="ts">
	import { onDestroy, tick, untrack } from 'svelte';
	import { api, reasonFor, unwrap } from '$lib/api/client';
	import BooksProblem from '$lib/books/BooksProblem.svelte';
	import { reload } from '$lib/moves';
	import { Button, focusLost, LoadProblem, Notice, PageHeader } from '$lib/ui';
	import ConnectionSection from './ConnectionSection.svelte';
	import { describeSync, describeVisit, loadBanksPage, type Connection, type Result } from './data';
	import PlaidForm from './PlaidForm.svelte';
	import TokenForm from './TokenForm.svelte';
	import type { PageProps } from './$types';

	const EVERY_THREE_SECONDS = 3000;

	let { data }: PageProps = $props();

	/** What the page shows. It refreshes itself after a change. */
	let page = $derived(data);
	let results = $state.raw<Result[]>([]);
	/** The load after a change failed, so the page may show what was there before it. */
	let isStale = $state(false);
	let busy = $state(false);
	/** The connection that is syncing. */
	let syncing = $state<string | null>(null);
	/** The open form: for connecting a bank, or for going to Plaid from the connection it names. */
	let opened = $state<string | null>(null);
	/** Someone may still be at Plaid's page. */
	let waiting = $derived(data.state === 'ready' && data.plaid.waiting);
	/** Why it isn't known what they did there. */
	let waitingError = $state<string | null>(null);
	let isAsking = false;
	/** How many of Plaid's pages were opened here. */
	let visits = 0;
	let refreshes = 0;
	let body: HTMLElement | undefined = $state();
	let isGone = false;

	const connections = $derived(page.state === 'ready' ? page.connections : []);
	const accounts = $derived(page.state === 'ready' ? page.accounts : []);
	const result = $derived(results.find(({ at }) => at === null));
	const done = $derived((results.length === 1 && results[0]?.text) || 'That worked');
	const hasPlaid = $derived(page.state === 'ready' && page.plaid.ready);
	const free = $derived.by(() => {
		const listed = connections.flatMap((c) => c.accounts.filter((at) => at.listed));
		const kept = new Set(listed.map((at) => at.account));
		return accounts.filter((account) => account.closed === null && !kept.has(account.id));
	});

	async function refresh() {
		const turn = ++refreshes;
		const next = await loadBanksPage();
		if (isGone || turn !== refreshes) {
			return;
		}
		isStale = next.state === 'failed';
		if (!isStale) {
			page = next;
		}
	}

	async function focusOnResult() {
		await tick();
		body?.querySelector<HTMLElement>('[data-result]')?.focus();
	}

	async function refreshAgain() {
		await refresh();
		if (!isStale && results.length === 0) {
			body?.querySelector<HTMLElement>('h1')?.focus();
		} else {
			await focusOnResult();
		}
	}

	/** Show what a change led to: at once at its connection, and everywhere after a refresh. */
	async function finish(next: Result[], change: (shown: Connection[]) => Connection[]) {
		if (isGone) {
			return;
		}
		if (page.state === 'ready') {
			page = { ...page, connections: change(page.connections) };
		}
		await refresh();
		results = next;
		if (next.length > 0 || isStale) {
			await focusOnResult();
		}
	}

	async function connect(token: string) {
		busy = true;
		results = [];
		try {
			const added = await unwrap(api.POST('/api/connections/simplefin', { body: { token } }));
			opened = null;
			await finish([{ at: null, text: `Connected ${added.name}.` }], (shown) => [...shown, added]);
		} finally {
			busy = false;
		}
	}

	function finishAt(id: string, text: string | null, changed: Connection | null) {
		return finish(text === null ? [] : [{ at: changed && id, text }], (shown) =>
			changed ? put(shown, changed) : shown.filter((connection) => connection.id !== id)
		);
	}

	function put(shown: Connection[], changed: Connection): Connection[] {
		return shown.some(({ id }) => id === changed.id)
			? shown.map((connection) => (connection.id === changed.id ? changed : connection))
			: [...shown, changed];
	}

	/** Sync one after the other. One that fails doesn't stop the next. */
	async function sync(chosen: Connection[]) {
		busy = true;
		results = [];
		let isChanged = false;
		for (const before of chosen) {
			const params = { path: { connection_id: before.id } };
			syncing = before.id;
			try {
				const synced = await unwrap(api.POST('/api/connections/{connection_id}/sync', { params }));
				const text = describeSync(before, synced);
				isChanged = true;
				if (isGone) {
					continue; // the others are synced all the same
				}
				if (page.state === 'ready') {
					page = { ...page, connections: put(page.connections, synced.connection) };
				}
				results = text === null ? results : [...results, { at: before.id, text }];
			} catch (err) {
				results = [...results, { at: before.id, text: reasonFor(err), failed: true }];
			}
		}
		if (isChanged && !isGone) {
			await refresh();
		}
		syncing = null;
		busy = false;
		if (isStale || chosen.length === 1) {
			await focusOnResult();
		} else {
			await focusLost(() => body?.querySelector<HTMLElement>('[data-sync-all]'));
		}
	}

	/** See what someone did at Plaid's page. */
	async function askPlaid() {
		if (isAsking || document.visibilityState !== 'visible') {
			return;
		}
		isAsking = true;
		const visitsBefore = visits;
		const wasWaiting = waiting;
		const before = connections;
		try {
			const found = await unwrap(api.POST('/api/connections/plaid/links/finish'));
			let arrived = found.connections;
			waitingError = null;
			if (visits === visitsBefore) {
				waiting = found.waiting;
			}
			if (wasWaiting && !waiting && arrived.length === 0 && !found.gave_up) {
				// Another tab has got the answer, or this one just before it was loaded again.
				await refresh();
				arrived = connections.filter((now) => {
					const known = before.find(({ id }) => id === now.id);
					return !known || (known.problem?.needs_login && !now.problem);
				});
			}
			const isOver = arrived.length > 0 || (found.gave_up && !waiting);
			if (isOver && opened !== 'simplefin') {
				opened = null;
			}
			if (arrived.length > 0) {
				const next = arrived.map((now) => {
					const known = before.find(({ id }) => id === now.id);
					return { at: now.id, text: describeVisit(known, now) };
				});
				await finish(next, (shown) => arrived.reduce(put, shown));
			} else if (found.gave_up) {
				results = [{ at: null, text: 'Nothing was connected.' }];
				await focusOnResult();
			}
		} catch (err) {
			waitingError = waiting ? reasonFor(err) : null;
		} finally {
			isAsking = false;
		}
	}

	function open(form: string) {
		results = [];
		opened = form;
	}

	async function close() {
		const opener = connections.some(({ id }) => id === opened)
			? `[data-connection="${opened}"] [data-plaid]`
			: `[data-connect="${opened}"]`;
		opened = null;
		await tick();
		body?.querySelector<HTMLElement>(opener)?.focus();
	}

	$effect(() => {
		if (hasPlaid) {
			void untrack(askPlaid);
		}
	});

	$effect(() => {
		if (waiting) {
			const timer = setInterval(() => void askPlaid(), EVERY_THREE_SECONDS);
			return () => clearInterval(timer);
		}
	});

	onDestroy(() => {
		isGone = true;
	});
</script>

<svelte:document
	onvisibilitychange={() => {
		if (hasPlaid) {
			void askPlaid();
		}
	}}
/>

{#snippet plaidForm(title: string, connection: string | null)}
	{#if page.state === 'ready'}
		<PlaidForm
			{title}
			{connection}
			keys={page.plaid}
			{waiting}
			onlink={() => {
				visits += 1;
				waiting = true;
			}}
			oncancel={close}
		/>
	{/if}
{/snippet}

<div bind:this={body}>
	<PageHeader title="Banks">
		{#snippet actions()}
			{#if connections.length > 1}
				<Button data-sync-all disabled={busy || isStale} onclick={() => sync(connections)}
					>Sync all</Button
				>
			{/if}
			{#if page.state === 'ready'}
				<Button
					data-connect="plaid"
					aria-expanded={opened === 'plaid' ? 'true' : undefined}
					disabled={busy || isStale}
					onclick={() => open('plaid')}>Connect with Plaid</Button
				>
			{/if}
			{#if connections.length > 0 || opened === 'plaid'}
				<Button
					data-connect="simplefin"
					aria-expanded={opened === 'simplefin' ? 'true' : undefined}
					disabled={busy || isStale}
					onclick={() => open('simplefin')}>Connect SimpleFIN</Button
				>
			{/if}
		{/snippet}
	</PageHeader>

	<BooksProblem problem={page.problem} />

	{#if page.state === 'failed'}
		{#if page.reason !== page.problem}
			<LoadProblem reason={page.reason} onretry={reload} />
		{/if}
	{:else}
		{#if isStale}
			<div class="ui-section" tabindex="-1" data-result>
				<Notice tone="status">
					<div class="ui-stack ui-stack--sm">
						<p>
							{done}{done.endsWith('.') ? '' : '.'} But the page couldn't refresh, so it may show what
							was there before.
						</p>
						<div><Button onclick={refreshAgain}>Try again</Button></div>
					</div>
				</Notice>
			</div>
		{:else if result}
			<div class="ui-section" tabindex="-1" data-result>
				<Notice tone="status">{result.text}</Notice>
			</div>
		{/if}

		{#if waitingError}
			<div class="ui-section">
				<Notice tone="error">{waitingError}</Notice>
			</div>
		{/if}

		{#if connections.length === 0}
			<div class="ui-section">
				<p>No banks connected yet</p>
				{#if opened === null}
					<TokenForm title="Connect SimpleFIN" action="Connect" {busy} onuse={connect} />
				{/if}
			</div>
		{/if}
		{#if opened === 'plaid'}
			<div class="ui-section">
				{@render plaidForm('Connect with Plaid', null)}
			</div>
		{:else if opened === 'simplefin'}
			<div class="ui-section">
				<TokenForm
					title="Connect SimpleFIN"
					action="Connect"
					{busy}
					startsHere
					onuse={connect}
					oncancel={close}
				/>
			</div>
		{/if}

		{#each connections as connection (connection.id)}
			{#snippet itsPlaidForm(title: string)}
				{@render plaidForm(title, connection.id)}
			{/snippet}
			<ConnectionSection
				{connection}
				{accounts}
				{free}
				banks={page.banks}
				result={results.find(({ at }) => at === connection.id) ?? null}
				isSyncing={syncing === connection.id}
				plaidForm={opened === connection.id ? itsPlaidForm : null}
				bind:busy
				{isStale}
				onstart={() => (results = [])}
				onsync={() => sync([connection])}
				onplaid={(isOpen) => {
					if (isOpen) {
						open(connection.id);
					} else if (opened === connection.id) {
						opened = null;
					}
				}}
				ondone={(text, changed) => finishAt(connection.id, text, changed)}
			/>
		{/each}
	{/if}
</div>
