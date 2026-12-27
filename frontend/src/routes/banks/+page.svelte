<script lang="ts">
	import { onDestroy, tick, untrack } from 'svelte';
	import { SvelteSet } from 'svelte/reactivity';
	import { api, ApiError, reasonFor, unwrap } from '$lib/api/client';
	import BooksProblem from '$lib/books/BooksProblem.svelte';
	import { reload } from '$lib/moves';
	import { Button, focusLost, LoadProblem, Notice, PageHeader } from '$lib/ui';
	import ConnectionSection from './ConnectionSection.svelte';
	import {
		afterSync,
		describeBringingIn,
		describeSync,
		describeSyncs,
		describeVisit,
		loadBanksPage,
		type BanksPage,
		type Connection,
		type Result,
		type Said
	} from './data';
	import PlaidForm from './PlaidForm.svelte';
	import TokenForm from './TokenForm.svelte';
	import SaidText from './SaidText.svelte';
	import type { PageProps } from './$types';

	const EVERY_THREE_SECONDS = 3000;
	const EVERY_HALF_MINUTE = 30_000;

	let { data }: PageProps = $props();

	/** What the page shows. It refreshes itself after a change. */
	let page: BanksPage = $derived(data);
	let results = $state.raw<Result[]>([]);
	/** The load after a change failed, so the page may show what was there before it. */
	let isStale = $state(false);
	/** The connections at which something runs. The others can be used meanwhile. */
	const busy = new SvelteSet<string>();
	/** Those of them that are syncing. */
	const syncing = new SvelteSet<string>();
	let isConnecting = $state(false);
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
	let isRefreshing = false;
	let body: HTMLElement | undefined = $state();
	let isGone = false;

	const connections = $derived(page.state === 'ready' ? page.connections : []);
	const accounts = $derived(page.state === 'ready' ? page.accounts : []);
	const result = $derived(results.find(({ at }) => at === null));
	const done = $derived((results.length === 1 && results[0]?.text) || 'That worked');
	const idle = $derived(connections.filter(({ id }) => !busy.has(id)));
	/** Something goes on that the page wants to follow, whoever started it. */
	const isWatching = $derived(busy.size > 0 || idle.some(({ syncing }) => syncing));
	const hasPlaid = $derived(page.state === 'ready' && page.plaid.ready);
	/** Without a bank yet, both ways to connect one are explained instead of being on top. */
	const isChoosing = $derived(hasPlaid && connections.length === 0 && opened === null);
	const hasAccounts = $derived(connections.some((c) => c.accounts.some((at) => at.account)));
	const free = $derived.by(() => {
		const listed = connections.flatMap((c) => c.accounts.filter((at) => at.listed));
		const kept = new Set(listed.map((at) => at.account));
		return accounts.filter((account) => account.closed === null && !kept.has(account.id));
	});

	/** Load the page's data again, after a change or to see whether there was one. */
	async function refresh(isChanged = true) {
		const turn = ++refreshes;
		isRefreshing = true;
		const next = await loadBanksPage();
		if (isGone || turn !== refreshes) {
			return;
		}
		isRefreshing = false;
		if (next.state === 'ready') {
			const before = connections;
			page = next;
			isStale = false;
			tell(before);
		} else if (isChanged) {
			isStale = true;
		}
	}

	/** Say what syncs have done since `before` that weren't started here. */
	function tell(before: Connection[]) {
		for (const now of idle) {
			const known = before.find(({ id }) => id === now.id);
			if (known && now.last_sync?.at !== known.last_sync?.at) {
				const said = (known.waiting_for_history ? describeBringingIn : describeSync)(known, now);
				const others = results.filter(({ at }) => at !== now.id);
				results = said ? [...others, { at: now.id, ...said }] : others;
			}
		}
	}

	async function look() {
		const isVisible = document.visibilityState === 'visible';
		if (page.state === 'ready' && !isStale && !isRefreshing && isVisible) {
			await refresh(false);
		}
	}

	/**
	 * Move focus to what a change led to, at a connection or on top of the page. It stays where it
	 * is if someone does something else by now, because a change can take minutes.
	 */
	async function focusOnResult(at: string | null) {
		await tick();
		const section = body?.querySelector<HTMLElement>(`[data-connection="${at}"]`);
		const { activeElement: active } = document;
		if (
			!active ||
			active === document.body ||
			!body?.contains(active) ||
			section?.contains(active)
		) {
			const place = isStale ? body : (section ?? body);
			place?.querySelector<HTMLElement>('[data-result]')?.focus();
		}
	}

	/** Forget what was done at a connection, and on top of the page. */
	function clear(id?: string) {
		results = results.filter(({ at }) => at !== null && at !== id);
	}

	async function refreshAgain() {
		await refresh();
		if (!isStale && results.length === 0) {
			body?.querySelector<HTMLElement>('h1')?.focus();
		} else {
			await focusOnResult(results[0]?.at ?? null);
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
		results = [...results.filter(({ at }) => !next.some((one) => one.at === at)), ...next];
		if (next.length > 0 || isStale) {
			await focusOnResult(next[0]?.at ?? null);
		}
	}

	async function connect(token: string) {
		isConnecting = true;
		clear();
		try {
			const added = await unwrap(api.POST('/api/connections/simplefin', { body: { token } }));
			opened = null;
			await finish([{ at: added.id, text: describeVisit(undefined, added) }], (shown) => [
				...shown,
				added
			]);
		} finally {
			isConnecting = false;
		}
	}

	function finishAt(id: string, said: Said | null, changed: Connection | null) {
		return finish(said === null ? [] : [{ at: changed && id, ...said }], (shown) =>
			changed ? put(shown, changed) : shown.filter((connection) => connection.id !== id)
		);
	}

	function put(shown: Connection[], changed: Connection): Connection[] {
		return shown.some(({ id }) => id === changed.id)
			? shown.map((connection) => (connection.id === changed.id ? changed : connection))
			: [...shown, changed];
	}

	/** Show the sync that was in the way of another one. False if there is none to be seen. */
	async function showOther(before: Connection): Promise<boolean> {
		await refresh(false);
		const now = connections.find(({ id }) => id === before.id);
		const said = now && describeSync(before, now);
		results = said ? [...results, { at: before.id, ...said }] : results;
		return now !== undefined && (now.syncing || now.last_sync?.at !== before.last_sync?.at);
	}

	/** Sync one after the other. One that fails doesn't stop the next. */
	async function sync(chosen: Connection[]) {
		let isChanged = false;
		for (const { id } of chosen) {
			busy.add(id);
			clear(id);
		}
		for (const before of chosen) {
			const params = { path: { connection_id: before.id } };
			syncing.add(before.id);
			try {
				const answer = api.POST('/api/connections/{connection_id}/sync', { params });
				const now = await afterSync(before, unwrap(answer));
				const said = describeSync(before, now);
				isChanged = true;
				if (isGone) {
					continue; // the others are synced all the same
				}
				if (page.state === 'ready') {
					page = { ...page, connections: put(page.connections, now) };
				}
				results = said === null ? results : [...results, { at: before.id, ...said }];
			} catch (err) {
				if (!(err instanceof ApiError && err.status === 409 && (await showOther(before)))) {
					results = [...results, { at: before.id, text: reasonFor(err), failed: true }];
				}
			} finally {
				syncing.delete(before.id);
			}
		}
		if (!isGone) {
			await refresh(isChanged);
			// A failure is also what the connection says by now.
			results = results.filter(
				({ at, text, failed }) =>
					!failed || connections.find(({ id }) => id === at)?.problem?.message !== text
			);
			if (chosen.length > 1) {
				results = [...results, { at: null, ...describeSyncs(chosen, connections) }];
			}
		}
		for (const { id } of chosen) {
			busy.delete(id);
		}
		if (isStale || chosen.length === 1) {
			await focusOnResult(chosen[0]?.id ?? null);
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
					return !known || (known.problem?.needs_login && !now.problem?.needs_login);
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
				clear();
				await finish(next, (shown) => arrived.reduce(put, shown));
			} else if (found.gave_up) {
				const at = found.gave_up_on ?? null;
				clear(at ?? undefined);
				const text = at === null ? 'Nothing was connected.' : 'Nothing was changed.';
				results = [...results, { at, text }];
				await focusOnResult(at);
			}
		} catch (err) {
			waitingError = waiting ? reasonFor(err) : null;
		} finally {
			isAsking = false;
		}
	}

	function open(form: string) {
		clear(form);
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

	$effect(() => {
		const timer = setInterval(
			() => void look(),
			isWatching ? EVERY_THREE_SECONDS : EVERY_HALF_MINUTE
		);
		return () => clearInterval(timer);
	});

	onDestroy(() => {
		isGone = true;
	});
</script>

<svelte:document
	onvisibilitychange={() => {
		void look();
		if (hasPlaid) {
			void askPlaid();
		}
	}}
/>

{#snippet plaidForm(title: string, about: string | null, connection: string | null)}
	{#if page.state === 'ready'}
		<PlaidForm
			{title}
			{about}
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
				<Button
					variant={hasAccounts ? 'primary' : 'secondary'}
					data-sync-all
					disabled={idle.length === 0 || isStale}
					onclick={() => sync(idle)}>Sync all</Button
				>
			{/if}
			{#if page.state === 'ready' && !isChoosing}
				<Button
					data-connect="plaid"
					aria-expanded={opened === 'plaid' ? 'true' : undefined}
					disabled={isConnecting || isStale}
					onclick={() => open('plaid')}>Connect with Plaid</Button
				>
			{/if}
			{#if connections.length > 0 || opened === 'plaid'}
				<Button
					data-connect="simplefin"
					aria-expanded={opened === 'simplefin' ? 'true' : undefined}
					disabled={isConnecting || isStale}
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
				<Notice tone={result.failed ? 'error' : 'status'}><SaidText said={result} /></Notice>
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
				{#if isChoosing}
					<div class="ui-compare">
						<div class="ui-panel ui-stack">
							<h2 class="ui-panel__title">Plaid</h2>
							<p>You log in to each of your banks on Plaid's page.</p>
							<div>
								<Button data-connect="plaid" onclick={() => open('plaid')}
									>Connect with Plaid</Button
								>
							</div>
						</div>
						<div class="ui-panel ui-stack">
							<h2 class="ui-panel__title">SimpleFIN</h2>
							<p>Add your banks at SimpleFIN. It gives you a token to paste here.</p>
							<div>
								<Button data-connect="simplefin" onclick={() => open('simplefin')}
									>Connect SimpleFIN</Button
								>
							</div>
						</div>
					</div>
				{:else if opened === null}
					<TokenForm
						title="Connect SimpleFIN"
						action="Connect"
						busy={isConnecting}
						onuse={connect}
					/>
				{/if}
			</div>
		{/if}
		{#if opened === 'plaid'}
			<div class="ui-section">
				{@render plaidForm('Connect with Plaid', null, null)}
			</div>
		{:else if opened === 'simplefin'}
			<div class="ui-section">
				<TokenForm
					title="Connect SimpleFIN"
					action="Connect"
					busy={isConnecting}
					startsHere
					onuse={connect}
					oncancel={close}
				/>
			</div>
		{/if}

		{#each connections as connection (connection.id)}
			{#snippet itsPlaidForm(title: string, about: string | null)}
				{@render plaidForm(title, about, connection.id)}
			{/snippet}
			<ConnectionSection
				{connection}
				{accounts}
				{free}
				banks={page.banks}
				result={results.find(({ at }) => at === connection.id) ?? null}
				isSyncing={syncing.has(connection.id) || connection.syncing}
				isOnly={connections.length === 1}
				plaidForm={opened === connection.id ? itsPlaidForm : null}
				bind:busy={
					() => busy.has(connection.id) || connection.syncing,
					(isBusy) => (isBusy ? busy.add(connection.id) : busy.delete(connection.id))
				}
				{isStale}
				onstart={() => clear(connection.id)}
				onsync={() => sync([connection])}
				onplaid={(isOpen) => {
					if (isOpen) {
						open(connection.id);
					} else if (opened === connection.id) {
						opened = null;
					}
				}}
				ondone={(said, changed) => finishAt(connection.id, said, changed)}
			/>
		{/each}
	{/if}
</div>
