<script lang="ts">
	import { onMount } from 'svelte';
	import { api, reasonFor, unwrap, type Schemas } from '$lib/api/client';
	import { Button, Notice } from '$lib/ui';

	interface Props {
		title: string;
		/** What it's for, if the title doesn't say it. */
		about: string | null;
		/** The connection to go to Plaid for, or null for a new one. */
		connection: string | null;
		keys: Schemas['PlaidOut'];
		/** Whether Plaid's page still works and nobody is done there. */
		waiting: boolean;
		/** There's a page at Plaid to wait for. */
		onlink: () => void;
		oncancel: () => void;
	}

	let { title, about, connection, keys, waiting, onlink, oncancel }: Props = $props();

	let url = $state<string | null>(null);
	let error = $state<string | null>(null);
	let isGetting = $state(false);
	/** Someone went there. */
	let isFollowed = $state(false);
	let form: HTMLFormElement | undefined = $state();

	const id = $props.id();
	const isOver = $derived(url !== null && !waiting);
	const status = $derived.by(() => {
		if (isGetting) {
			return "Getting Plaid's page…";
		}
		return isFollowed && waiting ? 'Waiting for you to finish at Plaid…' : '';
	});

	async function getLink() {
		isGetting = true;
		error = null;
		url = null;
		isFollowed = false;
		try {
			const link = await unwrap(api.POST('/api/connections/plaid/links', { body: { connection } }));
			onlink();
			url = link.url;
		} catch (err) {
			error = reasonFor(err);
		}
		isGetting = false;
	}

	onMount(() => {
		form?.focus();
		if (keys.ready) {
			void getLink();
		}
	});
</script>

<form class="ui-panel" aria-labelledby="{id}-title" tabindex="-1" bind:this={form}>
	<div class="ui-form">
		<h2 id="{id}-title" class="ui-panel__title">{title}</h2>
		{#if about}
			<p>{about}</p>
		{/if}
		{#if keys.ready}
			<p>
				Plaid asks for your bank and your login on a page of its own. This app never sees your
				password.
			</p>
			{#if connection === null}
				<p>
					Plaid's trial plan allows 10 connections in total. Disconnecting a bank doesn't free one.
				</p>
			{/if}
			{#if keys.sandbox}
				<p>These are Plaid's test banks, not real ones.</p>
			{/if}
			{#if error}
				<Notice tone="error">{error}</Notice>
			{:else if isOver}
				<Notice tone="error">This page at Plaid doesn't work any more.</Notice>
			{:else if url}
				<div>
					<p>This opens a new tab. Come back here when you're done.</p>
					<a
						class="ui-inline-link"
						href={url}
						target="_blank"
						rel="noreferrer"
						onclick={() => (isFollowed = true)}>Continue at Plaid</a
					>
				</div>
			{/if}
		{:else}
			<p>To use Plaid, this app needs your keys</p>
			<p>
				Get them in Plaid's dashboard, put each into a file, and say where the files are in
				<code>PLAID_CLIENT_ID_FILE</code> and <code>PLAID_SECRET_FILE</code>.
			</p>
		{/if}
		<div class="ui-form__actions">
			{#if error || isOver}
				<Button variant="primary" onclick={getLink}>Try again</Button>
			{/if}
			<Button onclick={oncancel}>Cancel</Button>
			<span class="ui-form__saving" role="status">{status}</span>
		</div>
	</div>
</form>
