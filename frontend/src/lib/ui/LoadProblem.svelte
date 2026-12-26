<script lang="ts">
	import Button from './Button.svelte';
	import Notice from './Notice.svelte';
	import Reason from './Reason.svelte';

	interface Props {
		reason: string;
		disabled?: boolean;
		onretry: () => Promise<void>;
	}

	let { reason, disabled = false, onretry }: Props = $props();

	let attempts = $state(0);
	let trying = $state(false);

	async function retry() {
		trying = true;
		await onretry();
		trying = false;
		attempts += 1;
	}
</script>

<!-- Replaced after each attempt, so that a screen reader announces a problem that remains. -->
{#key attempts}
	<Notice tone="error">
		<div class="ui-stack ui-stack--sm">
			<Reason {reason} />
			<div><Button disabled={disabled || trying} onclick={retry}>Try again</Button></div>
		</div>
	</Notice>
{/key}
