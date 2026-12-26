<script lang="ts">
	import { onDestroy, tick } from 'svelte';
	import { api, reasonFor, unwrap, type Schemas } from '$lib/api/client';
	import { formatQuantity, formatRecentDate, formatRecentMoment } from '$lib/format';
	import { accountAddress } from '$lib/navigation';
	import { Button, Notice } from '$lib/ui';
	import type { Account } from '../accounts/data';
	import BringInForm from './BringInForm.svelte';
	import { describeSync, tellApart, type Connection } from './data';
	import ProblemNotice from './ProblemNotice.svelte';
	import TokenForm from './TokenForm.svelte';

	interface Props {
		connection: Connection;
		accounts: Account[];
		/** The accounts in the books that no bank keeps. */
		free: Account[];
		banks: string[];
		/** What the last thing that was done here led to. */
		result: string | null;
		/** Whether anything on the page is running, so that nothing else can start. */
		busy: boolean;
		/** The page may show what was there before the last change. */
		isStale: boolean;
		onstart: () => void;
		/** Something was done, with what to say about it and what the connection is like now. */
		ondone: (text: string | null, connection: Connection | null) => Promise<void>;
	}

	let {
		connection,
		accounts,
		free,
		banks,
		result,
		busy = $bindable(),
		isStale,
		onstart,
		ondone
	}: Props = $props();

	let open = $state<'token' | 'disconnect' | null>(null);
	let running = $state<'sync' | 'disconnect' | null>(null);
	let error = $state<string | null>(null);
	let section: HTMLElement | undefined = $state();
	let isGone = false;

	const id = $props.id();
	const here = $derived(
		connection.accounts
			.filter((at) => at.account !== null)
			.map((at) => {
				const account = accounts.find((known) => known.id === at.account);
				return { at, name: account?.name ?? at.name, bank: account?.bank ?? at.bank };
			})
	);
	const names = $derived(tellApart(here));
	const left = $derived(connection.accounts.filter((at) => at.account === null));

	async function focusOn(selector: string) {
		await tick();
		section?.querySelector<HTMLElement>(selector)?.focus();
	}

	/** Do one thing at a time. Raises if it fails. */
	async function run(act: () => Promise<void>) {
		busy = true;
		error = null;
		onstart();
		try {
			await act();
		} finally {
			busy = false;
		}
	}

	async function finishSync(synced: Schemas['SyncOut']) {
		// If SimpleFIN doesn't let the app in any more, the connection says why.
		const worked = synced.connection.synced !== connection.synced;
		await ondone(worked ? describeSync(synced) : null, synced.connection);
	}

	const path = $derived({ path: { connection_id: connection.id } });

	async function sync() {
		running = 'sync';
		try {
			await run(async () => {
				await finishSync(
					await unwrap(api.POST('/api/connections/{connection_id}/sync', { params: path }))
				);
			});
		} catch (err) {
			error = reasonFor(err);
		}
		running = null;
	}

	function bring(body: Schemas['BankAccountsIn']): Promise<void> {
		return run(async () => {
			await finishSync(
				await unwrap(api.POST('/api/connections/{connection_id}/accounts', { params: path, body }))
			);
		});
	}

	function useToken(token: string): Promise<void> {
		return run(async () => {
			const repaired = await unwrap(
				api.PUT('/api/connections/{connection_id}/token', { params: path, body: { token } })
			);
			open = null;
			await ondone(repaired.problem ? null : 'The new token works.', repaired);
			if (repaired.problem) {
				await focusOn('[data-token]');
			}
		});
	}

	async function disconnect() {
		running = 'disconnect';
		try {
			await run(async () => {
				await unwrap(api.DELETE('/api/connections/{connection_id}', { params: path }));
				await ondone(`Disconnected ${connection.name}.`, null);
			});
		} catch (err) {
			if (!isGone) {
				error = reasonFor(err);
			}
		}
		running = null;
	}

	function start(what: 'token' | 'disconnect') {
		error = null;
		onstart();
		open = what;
		if (what === 'disconnect') {
			void focusOn('[data-confirm]');
		}
	}

	function close() {
		const opener = open;
		open = null;
		void focusOn(`[data-${opener}]`);
	}

	onDestroy(() => {
		isGone = true;
	});
</script>

<section class="ui-section" aria-labelledby="{id}-name" bind:this={section}>
	<div class="ui-section__header">
		<div>
			<h2 id="{id}-name" class="ui-section__title">{connection.name}</h2>
			<p>
				{connection.synced ? `Synced ${formatRecentMoment(connection.synced)}` : 'Not synced yet'}
			</p>
		</div>
		<div class="ui-form__actions">
			<Button variant="primary" disabled={busy || isStale} onclick={sync}>
				{running === 'sync' ? 'Syncing…' : 'Sync'}
			</Button>
			<Button
				data-token
				aria-expanded={open === 'token' ? 'true' : undefined}
				disabled={busy || isStale}
				onclick={() => start('token')}>Use a new token</Button
			>
			{#if open !== 'disconnect'}
				<Button data-disconnect disabled={busy || isStale} onclick={() => start('disconnect')}
					>Disconnect</Button
				>
			{/if}
		</div>
	</div>

	{#if connection.problem}
		<ProblemNotice problem={connection.problem} />
	{/if}
	{#if error}
		<Notice tone="error">{error}</Notice>
	{/if}
	{#if result !== null}
		<div tabindex="-1" data-result>
			<Notice tone="status">{result}</Notice>
		</div>
	{/if}

	{#if open === 'token'}
		<TokenForm
			title="Use a new token"
			action="Use this token"
			{busy}
			startsHere
			onuse={useToken}
			oncancel={close}
		/>
	{:else if open === 'disconnect'}
		<div
			class="ui-panel ui-stack"
			role="group"
			aria-labelledby="{id}-confirm"
			tabindex="-1"
			data-confirm
		>
			<p id="{id}-confirm">
				Disconnect {connection.name}? The app forgets its access. Your accounts and transactions
				stay, and from then on you keep them by hand.
			</p>
			<div class="ui-form__actions">
				<Button disabled={busy} onclick={disconnect}>Disconnect</Button>
				<Button disabled={busy} onclick={close}>Keep it</Button>
			</div>
		</div>
	{/if}

	{#if here.length > 0}
		<ul class="ui-rows">
			{#each here as account (account.at.id)}
				{@const { at } = account}
				<li class="ui-rows__item">
					<div class="ui-rows__line">
						<a class="ui-inline-link" href={accountAddress(at.account ?? '')}>
							{names.get(account)}
						</a>
						<span class="ui-rows__figure">
							{formatQuantity(at.balance.quantity, at.balance.asset)}
							{at.balance.asset}
							<span class="ui-rows__note">{formatRecentDate(at.balance_date)}</span>
						</span>
					</div>
					{#if at.problem}
						<ProblemNotice problem={at.problem} />
					{/if}
				</li>
			{/each}
		</ul>
	{/if}
	{#if left.length > 0}
		{#key left.map((at) => at.id).join(' ')}
			<BringInForm {left} {free} {banks} busy={busy || isStale} onbring={bring} />
		{/key}
	{/if}
</section>
