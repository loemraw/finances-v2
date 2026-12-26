<script lang="ts">
	import { onDestroy, tick } from 'svelte';
	import { api, reasonFor, unwrap } from '$lib/api/client';
	import type { Asset } from '$lib/books/book';
	import { reload } from '$lib/moves';
	import {
		Button,
		focusFirstInvalid,
		Notice,
		Reason,
		SavingNote,
		SelectField,
		startOn,
		TextField
	} from '$lib/ui';
	import { MAX_LENGTH } from './data';

	/** Nothing has been chosen as the main asset yet. This offers to do it now. */
	let { assets }: { assets: Asset[] } = $props();

	const NEW = 'new';

	const id = $props.id();
	const held = $derived(assets.filter((asset) => asset.held));
	const options = $derived([
		{ value: '', label: 'Choose…' },
		...held.map(({ symbol, name }) => ({
			// Marked, because something held may be called "new" as well.
			value: `held ${symbol}`,
			label: name ? `${name} (${symbol})` : symbol
		})),
		{ value: NEW, label: 'Something new…' }
	]);

	let isOpen = $state(false);
	let choice = $state('');
	let code = $state('');
	let name = $state('');
	let errors = $state<{ choice?: string; code?: string }>({});
	let error = $state<string | null>(null);
	let saving = $state(false);
	let section: HTMLElement | undefined = $state();
	let form: HTMLFormElement | undefined = $state();
	let isGone = false;

	const isNew = $derived(choice === NEW);

	async function open() {
		isOpen = true;
		await tick();
		startOn(form?.querySelector<HTMLSelectElement>('select'));
	}

	async function close() {
		isOpen = false;
		error = null;
		errors = {};
		await tick();
		section?.querySelector('button')?.focus();
	}

	async function save(event: SubmitEvent) {
		event.preventDefault();
		if (saving) {
			return;
		}
		const symbol = isNew ? code.trim().toUpperCase() : choice.replace(/^held /, '');
		errors = {
			choice: isNew || choice ? undefined : 'Choose your main asset',
			code: isNew && !symbol ? 'Enter a code' : undefined
		};
		if (errors.choice || errors.code) {
			void focusFirstInvalid(form);
			return;
		}
		saving = true;
		error = null;
		try {
			await unwrap(
				api.PUT('/api/book/main', { body: { symbol, name: (isNew && name.trim()) || null } })
			);
		} catch (err) {
			const reason = reasonFor(err);
			saving = false;
			if (isNew && reason.startsWith('The code ')) {
				errors = { code: reason };
				void focusFirstInvalid(form);
			} else {
				error = reason;
			}
			return;
		}
		if (!isGone) {
			await reload();
			await tick();
			// Once the page has a main asset, this form is gone.
			document.querySelector('h1')?.focus();
			saving = false;
		}
	}

	onDestroy(() => {
		isGone = true;
	});
</script>

<div class="ui-section" bind:this={section}>
	{#if isOpen}
		<form class="ui-panel" aria-labelledby="{id}-title" novalidate onsubmit={save} bind:this={form}>
			<div class="ui-form">
				<h2 id="{id}-title" class="ui-panel__title">Choose your main asset</h2>
				<p>Net worth and all values are shown in it. It can't be changed later in the app.</p>
				<SelectField label="Main asset" {options} bind:value={choice} error={errors.choice} />
				{#if isNew}
					<div class="ui-form__row">
						<TextField
							label="Code"
							class="ui-field--short"
							mono
							maxlength={MAX_LENGTH.symbol}
							bind:value={code}
							error={errors.code}
							hint="For example, USD"
						/>
						<TextField
							label="Name"
							qualifier="optional"
							class="ui-field--grow"
							maxlength={MAX_LENGTH.name}
							bind:value={name}
							hint="For example, US Dollar"
						/>
					</div>
				{/if}
				{#if error}
					<Notice tone="error"><Reason reason={error} /></Notice>
				{/if}
				<div class="ui-form__actions">
					<Button type="submit" variant="primary">Save main asset</Button>
					<Button disabled={saving} onclick={close}>Cancel</Button>
					<SavingNote {saving} />
				</div>
			</div>
		</form>
	{:else}
		<p>To see your net worth and what everything is worth, choose what to count it in.</p>
		<div><Button onclick={open}>Choose your main asset</Button></div>
	{/if}
</div>
