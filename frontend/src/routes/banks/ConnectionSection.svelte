<script lang="ts">
	import { onDestroy, tick, type Snippet } from 'svelte';
	import { api, reasonFor, unwrap, type Schemas } from '$lib/api/client';
	import { formatTime, formatWhen } from '$lib/format';
	import { accountAddress } from '$lib/navigation';
	import { Button, Notice, SavingNote, SelectField } from '$lib/ui';
	import type { Account } from '../accounts/data';
	import BankBalance from './BankBalance.svelte';
	import BringInForm from './BringInForm.svelte';
	import {
		afterSync,
		describeBringingIn,
		nameAtBank,
		owedAnswer,
		problemAt,
		tellApart,
		type BankAccount,
		type Connection,
		type Result,
		type Said
	} from './data';
	import ProblemNotice from './ProblemNotice.svelte';
	import SaidText from './SaidText.svelte';
	import TokenForm from './TokenForm.svelte';

	interface Props {
		connection: Connection;
		accounts: Account[];
		/** The accounts in the books that no bank lists. */
		free: Account[];
		banks: string[];
		/** What the last thing that was done here led to. */
		result: Result | null;
		isSyncing: boolean;
		/** Whether it's the only one. Otherwise it's more likely that all are to be synced. */
		isOnly: boolean;
		/** The way to Plaid's page for this connection, while it's open. */
		plaidForm: Snippet<[title: string, about: string | null]> | null;
		/** Whether something is running here, so that nothing else can start. */
		busy: boolean;
		/** The page may show what was there before the last change. */
		isStale: boolean;
		onstart: () => void;
		onsync: () => void;
		onplaid: (isOpen: boolean) => void;
		/** Something was done, with what to say about it and what the connection is like now. */
		ondone: (said: Said | null, connection: Connection | null) => Promise<void>;
	}

	let {
		connection,
		accounts,
		free,
		banks,
		result,
		isSyncing,
		isOnly,
		plaidForm,
		busy = $bindable(),
		isStale,
		onstart,
		onsync,
		onplaid,
		ondone
	}: Props = $props();

	let open = $state<'token' | 'disconnect' | null>(null);
	/** Whether someone wants to bring in more than what's in, and whether they chose something. */
	let bringsMore = $state(false);
	let isFilledIn = $state(false);
	let error = $state<string | null>(null);
	/** The answer to what's owed that was given last, and what came of it. */
	let said = $state.raw<{ id: string; owed: string; state: 'saving' | 'saved' | null } | null>(
		null
	);
	let owedError = $state.raw<{ id: string; reason: string } | null>(null);
	let section: HTMLElement | undefined = $state();
	let isGone = false;

	const id = $props.id();
	const here = $derived(
		connection.accounts
			.filter((at) => at.account !== null)
			.map((at) => {
				const account = accounts.find((known) => known.id === at.account);
				const name = account?.name ?? nameAtBank(at, connection.accounts);
				return { at, account, name, bank: account?.bank ?? at.bank };
			})
	);
	const names = $derived(tellApart(here));
	const left = $derived(connection.accounts.filter((at) => at.account === null));
	/** What was left out on purpose is out of the way, but not what was refused or is filled in. */
	const isBringInOpen = $derived(
		here.length === 0 || bringsMore || isFilledIn || left.some((at) => at.problem)
	);
	const isPlaid = $derived(connection.provider === 'plaid');
	const atPlaid = $derived(
		connection.problem?.needs_login ? 'Log in again' : 'Choose accounts at the bank'
	);

	/** What only the person can do about the problem, so another sync won't help. */
	const needsPerson = $derived(
		(connection.problem?.needs_token || connection.problem?.needs_login) ?? false
	);

	async function focusOn(selector: string) {
		await tick();
		section?.querySelector<HTMLElement>(selector)?.focus();
	}

	/** Do one thing at a time. Raises if it fails. */
	async function run(act: () => Promise<void>) {
		busy = true;
		said = said?.state === 'saved' ? null : said;
		error = null;
		onstart();
		try {
			await act();
		} finally {
			busy = false;
		}
	}

	const path = $derived({ path: { connection_id: connection.id } });

	function sync() {
		said = said?.state === 'saved' ? null : said;
		error = null;
		onsync();
	}

	function bring(body: Schemas['BankAccountsIn']): Promise<void> {
		const before = connection;
		return run(async () => {
			const answer = api.POST('/api/connections/{connection_id}/accounts', { params: path, body });
			const asked = body.accounts.map(({ id }) => id);
			const now = await afterSync(before, unwrap(answer), asked);
			await ondone(describeBringingIn(before, now), now);
			bringsMore = false;
		});
	}

	function useToken(token: string): Promise<void> {
		return run(async () => {
			const repaired = await unwrap(
				api.PUT('/api/connections/{connection_id}/token', { params: path, body: { token } })
			);
			open = null;
			await ondone(repaired.problem ? null : { text: 'The new token works.' }, repaired);
			if (repaired.problem) {
				await focusOn('[data-token]');
			}
		});
	}

	async function disconnect() {
		try {
			await run(async () => {
				const answer = await unwrap(
					api.DELETE('/api/connections/{connection_id}', { params: path })
				);
				const note = answer?.note ? ` ${answer.note}` : '';
				await ondone({ text: `Disconnected ${connection.name}.${note}` }, null);
			});
		} catch (err) {
			if (!isGone) {
				error = reasonFor(err);
			}
		}
	}

	async function sayOwed(at: BankAccount, owed: string) {
		if (busy || owed === '') {
			return;
		}
		said = { id: at.id, owed, state: 'saving' };
		owedError = null;
		try {
			await run(async () => {
				const changed = await unwrap(
					api.PUT('/api/connections/{connection_id}/accounts/{account_id}', {
						params: { path: { connection_id: connection.id, account_id: at.id } },
						body: { owed: owed === 'yes' }
					})
				);
				await ondone(null, changed);
			});
			said = { id: at.id, owed, state: 'saved' };
		} catch (err) {
			said = null;
			owedError = { id: at.id, reason: reasonFor(err) };
		}
	}

	function start(what: 'token' | 'disconnect') {
		error = null;
		onstart();
		onplaid(false);
		open = what;
		if (what === 'disconnect') {
			void focusOn('[data-confirm]');
		}
	}

	function goToPlaid() {
		error = null;
		onstart();
		open = null;
		onplaid(true);
	}

	function bringMore() {
		bringsMore = true;
		void focusOn('[data-bring-in]');
	}

	function bringNoMore() {
		bringsMore = false;
		isFilledIn = false;
		void focusOn('[data-more]');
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

<section
	id={connection.id}
	class="ui-section"
	tabindex="-1"
	aria-labelledby="{id}-name"
	data-connection={connection.id}
	bind:this={section}
>
	<div class="ui-section__header">
		<div>
			<h2 id="{id}-name" class="ui-section__title">{connection.name}</h2>
			<p>
				{#if here.length === 0}
					Nothing brought in yet
				{:else}
					{connection.synced
						? `Synced ${formatWhen(connection.synced)}`
						: 'Not synced yet'}{connection.next_sync
						? `. Next at ${formatTime(connection.next_sync)}.`
						: ''}
				{/if}
			</p>
		</div>
		<div class="ui-form__actions">
			<Button
				variant={isOnly && here.length > 0 && !needsPerson ? 'primary' : 'secondary'}
				disabled={busy || isStale}
				onclick={sync}
			>
				{isSyncing ? 'Syncing…' : 'Sync'}
			</Button>
			{#if isPlaid}
				<Button
					data-plaid
					variant={needsPerson ? 'primary' : 'secondary'}
					aria-expanded={plaidForm ? 'true' : undefined}
					disabled={busy || isStale}
					onclick={goToPlaid}>{atPlaid}</Button
				>
			{:else}
				<Button
					data-token
					variant={needsPerson ? 'primary' : 'secondary'}
					aria-expanded={open === 'token' ? 'true' : undefined}
					disabled={busy || isStale}
					onclick={() => start('token')}>Use a new token</Button
				>
			{/if}
			{#if open !== 'disconnect'}
				<Button data-disconnect disabled={busy || isStale} onclick={() => start('disconnect')}
					>Disconnect</Button
				>
			{/if}
		</div>
	</div>

	{#if connection.waiting_for_history}
		<Notice tone="status">
			Waiting for your bank to send its history. This can take a few minutes.
		</Notice>
	{:else if connection.problem}
		<ProblemNotice problem={connection.problem} />
	{/if}
	{#if error ?? result?.failed}
		<Notice tone="error">{error ?? result?.text}</Notice>
	{:else if result && !isStale}
		<div tabindex="-1" data-result>
			<Notice tone="status"><SaidText said={result} /></Notice>
		</div>
	{/if}

	{@render plaidForm?.(
		atPlaid,
		connection.problem?.needs_login
			? null
			: 'Share another account with this app, or stop sharing one.'
	)}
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
				Disconnect {connection.name}? The app {isPlaid ? 'ends' : 'forgets'} its access. Your accounts
				and transactions stay, and from then on you keep them by hand.
			</p>
			{#if isPlaid}
				<p>
					The connection stays used up: Plaid's trial plan allows 10 in total, also counting the
					ones that are gone.
				</p>
			{/if}
			<div class="ui-form__actions">
				<Button disabled={busy} onclick={disconnect}>Disconnect</Button>
				<Button disabled={busy} onclick={close}>Keep it</Button>
			</div>
		</div>
	{/if}

	{#if here.length > 0}
		<ul class="ui-rows">
			{#each here as shown (shown.at.id)}
				{@const { at, account } = shown}
				{@const answer = owedAnswer(at)}
				{@const problem = problemAt(at, connection)}
				{@const saying = said?.id === at.id && said.state === 'saving' ? said.owed : null}
				<li class="ui-rows__item">
					<div class="ui-rows__line">
						<a class="ui-inline-link" href={accountAddress(at.account ?? '')}>
							{names.get(shown)}
						</a>
						<BankBalance {at} {account} />
					</div>
					{#if problem}
						<ProblemNotice {problem} />
					{/if}
					{#if answer !== null || saying !== null}
						<div class="ui-form">
							<SelectField
								label="Is this what you owe?"
								options={[
									...(answer === '' ? [{ value: '', label: 'Choose…' }] : []),
									{ value: 'yes', label: 'Yes' },
									{ value: 'no', label: 'No' }
								]}
								disabled={(busy && saying === null) || isStale}
								error={owedError?.id === at.id ? owedError.reason : undefined}
								bind:value={() => saying ?? answer ?? '', (owed) => void sayOwed(at, owed)}
							/>
							<SavingNote saving={saying !== null} />
							{#if said?.id === at.id && said.state === 'saved'}
								<p role="status">Saved.</p>
							{/if}
						</div>
					{/if}
				</li>
			{/each}
		</ul>
	{/if}
	{#if left.length > 0 && isBringInOpen}
		<BringInForm
			{left}
			{connection}
			{free}
			{banks}
			busy={busy || isStale}
			bind:isFilledIn
			onbring={bring}
			oncancel={bringsMore ? bringNoMore : undefined}
		/>
	{:else if left.length > 0}
		<div>
			<Button data-more disabled={busy || isStale} onclick={bringMore}>
				Bring in {left.length} more {left.length === 1 ? 'account' : 'accounts'}
			</Button>
		</div>
	{/if}
</section>
