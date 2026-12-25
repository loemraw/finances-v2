<script lang="ts">
	import { Button, Notice } from '$lib/ui';

	interface Props {
		reason: string;
		disabled?: boolean;
		onretry: () => void;
	}

	let { reason, disabled = false, onretry }: Props = $props();
</script>

<Notice tone="error">
	<div class="ui-stack ui-stack--sm">
		<p>{reason}</p>
		<div><Button {disabled} onclick={onretry}>Try again</Button></div>
	</div>
</Notice>
