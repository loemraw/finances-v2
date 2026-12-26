<script lang="ts">
	import { onMount, untrack } from 'svelte';
	import { Button, focusFirstInvalid, SavingNote, SelectField, startOn, TextField } from '$lib/ui';
	import { DIRECTIONS } from './data';

	interface Props {
		title: string;
		/** What it starts as: money going out or coming in. */
		direction: string;
		saving: boolean;
		disabled: boolean;
		/** Gets the category's full name. */
		onsave: (category: string) => Promise<void>;
		oncancel: () => void;
	}

	let { title, direction, saving, disabled, onsave, oncancel }: Props = $props();

	let name = $state('');
	let root = $state(untrack(() => direction));
	let problem = $state<string | undefined>();
	let form: HTMLFormElement | undefined = $state();

	async function save(event: SubmitEvent) {
		event.preventDefault();
		if (saving) {
			return;
		}
		// People write "Food: Snacks", as the page does.
		const parts = name.split(':').map((part) => part.trim());
		problem = parts.every(Boolean) ? undefined : 'Enter a name';
		if (problem) {
			void focusFirstInvalid(form);
			return;
		}
		await onsave([root, ...parts].join(':'));
	}

	onMount(() => startOn(form?.querySelector('input')));
</script>

<form
	class="ui-form"
	aria-label="New category for {title}"
	novalidate
	onsubmit={save}
	bind:this={form}
>
	<div class="ui-form__row">
		<TextField
			label="Name"
			bind:value={name}
			error={problem}
			hint="For example, Food: Snacks"
			maxlength={120}
		/>
		<SelectField label="What is it?" options={DIRECTIONS} bind:value={root} />
	</div>
	<div class="ui-form__actions">
		<Button type="submit" variant="primary" {disabled}>Save</Button>
		<Button disabled={saving} onclick={oncancel}>Cancel</Button>
		<SavingNote {saving} />
	</div>
</form>
