import { Extension, Node, type JSONContent } from "@tiptap/core";
import Placeholder from "@tiptap/extension-placeholder";
import { Selection } from "@tiptap/pm/state";
import {
  EditorContent,
  NodeViewWrapper,
  ReactNodeViewRenderer,
  useEditor,
  type NodeViewProps,
} from "@tiptap/react";
import StarterKit from "@tiptap/starter-kit";
import {
  createContext,
  use,
  useCallback,
  useEffect,
  useImperativeHandle,
  useMemo,
  useRef,
  type RefObject,
} from "react";
import { CitationChip } from "./CitationChip";
import { softwareKeyboardOpen } from "../lib/softwareKeyboard";
import { ChatCitationRevealContext } from "./chatCitationContext";
import { serializeChatCitation, type ChatCitation } from "./chatCitations";
import {
  CITATION_NODE,
  citationNode,
  docToPrompt,
  promptToDoc,
  type ComposerNode,
} from "./composerDoc";

export interface ComposerPromptEditorHandle {
  /** Drops a quote in at the caret, as T3 Code's composer does. */
  insertCitation: (citation: ChatCitation) => void;
  focus: () => void;
}

const ComposerSubmitContext = createContext<(() => void) | null>(null);

const asContent = (doc: ComposerNode) => doc as unknown as JSONContent;

/** The chip is one atom: the caret steps over it and Backspace removes it whole. */
const CitationExtension = Node.create({
  name: CITATION_NODE,
  group: "inline",
  inline: true,
  atom: true,
  selectable: true,
  addAttributes() {
    return {
      citation: { default: null },
      source: { default: "" },
    };
  },
  parseHTML() {
    return [{ tag: "span[data-composer-citation]" }];
  },
  renderHTML({ HTMLAttributes }) {
    return ["span", { "data-composer-citation": "", ...HTMLAttributes }];
  },
  addNodeView() {
    return ReactNodeViewRenderer(CitationNodeView);
  },
});

function CitationNodeView({ node, editor, getPos }: NodeViewProps) {
  const reveal = use(ChatCitationRevealContext);
  const submit = use(ComposerSubmitContext);
  const citation = node.attrs.citation as ChatCitation | null;

  const nodePos = useCallback(() => {
    const pos = typeof getPos === "function" ? getPos() : null;
    return typeof pos === "number" ? pos : null;
  }, [getPos]);

  const replaceCitation = useCallback(
    (next: ChatCitation) => {
      if (!editor.isEditable) return;
      const pos = nodePos();
      if (pos === null) return;
      const current = editor.state.doc.nodeAt(pos);
      if (!current || current.type.name !== CITATION_NODE) return;
      editor.view.dispatch(
        editor.state.tr.setNodeMarkup(pos, undefined, {
          ...current.attrs,
          citation: next,
          source: serializeChatCitation(next),
        }),
      );
    },
    [editor, nodePos],
  );

  const remove = useCallback(() => {
    if (!editor.isEditable) return;
    const pos = nodePos();
    if (pos === null) return;
    const current = editor.state.doc.nodeAt(pos);
    if (!current) return;
    editor.chain().focus().deleteRange({ from: pos, to: pos + current.nodeSize }).run();
  }, [editor, nodePos]);

  if (!citation) return null;
  return (
    <NodeViewWrapper
      as="span"
      className="composer-citation-node"
      contentEditable={false}
      spellCheck={false}
      data-composer-citation-chip="true"
    >
      <CitationChip
        citation={citation}
        composer
        onReveal={(quoted) => reveal?.(quoted)}
        onRemove={remove}
        onComment={replaceCitation}
        onCommentAndSend={(next) => {
          replaceCitation(next);
          submit?.();
        }}
      />
    </NodeViewWrapper>
  );
}

interface Props {
  value: string;
  onChange: (value: string) => void;
  onSubmit: () => void;
  /** Esc in the box. Returns true when it acted (it stopped a running reply). */
  onEscape?: () => boolean;
  /**
   * Queue and steer keys, as in T3 Code. Each returns true when it acted;
   * otherwise the key does what it normally does (Mod-Enter starts a new line).
   * Mod-Enter submits with the opposite follow-up action, Mod-Shift-Enter sends
   * the first queued message now, Alt-ArrowUp edits the last queued one.
   */
  onAlternateSubmit?: () => boolean;
  onSendQueuedNow?: () => boolean;
  onEditQueued?: () => boolean;
  placeholder: string;
  handleRef: RefObject<ComposerPromptEditorHandle | null>;
  /** Files pasted into the box (images). Returning true keeps them out of the text. */
  onPasteFiles?: (files: File[]) => boolean;
  /** Put the cursor at the end of the box when it is created. */
  autoFocus?: boolean;
}

/**
 * The composer, modelled on T3 Code's: plain text with cited quotes sitting
 * inline as chips exactly where the seller dropped them, serialized back to a
 * markdown prompt whose quotes are links.
 */
const editorPlaceholders = new WeakMap<object, string>();

export function ComposerPromptEditor({
  value,
  onChange,
  onSubmit,
  onEscape,
  onAlternateSubmit,
  onSendQueuedNow,
  onEditQueued,
  placeholder,
  handleRef,
  onPasteFiles,
  autoFocus = false,
}: Props) {
  const submitRef = useRef(onSubmit);
  const escapeRef = useRef(onEscape);
  const queueKeysRef = useRef({ onAlternateSubmit, onSendQueuedNow, onEditQueued });
  const pasteFilesRef = useRef(onPasteFiles);
  useEffect(() => {
    submitRef.current = onSubmit;
    escapeRef.current = onEscape;
    queueKeysRef.current = { onAlternateSubmit, onSendQueuedNow, onEditQueued };
    pasteFilesRef.current = onPasteFiles;
  });

  const extensions = useMemo(
    () => [
      StarterKit.configure({
        // Prose formatting belongs to the reply, not the seller's prompt: the
        // composer stays plain text plus chips.
        blockquote: false,
        bold: false,
        bulletList: false,
        code: false,
        codeBlock: false,
        heading: false,
        horizontalRule: false,
        italic: false,
        listItem: false,
        orderedList: false,
        strike: false,
        link: false,
        underline: false,
      }),
      CitationExtension,
      Placeholder.configure({
        placeholder: ({ editor: instance }) => editorPlaceholders.get(instance) ?? "",
      }),
      Extension.create({
        name: "composer-submit",
        // Ahead of StarterKit's hard break, which also claims Mod-Enter.
        priority: 1000,
        addKeyboardShortcuts: () => ({
          "Mod-Enter": () => queueKeysRef.current.onAlternateSubmit?.() ?? false,
          "Mod-Shift-Enter": () => queueKeysRef.current.onSendQueuedNow?.() ?? false,
          "Alt-ArrowUp": () => queueKeysRef.current.onEditQueued?.() ?? false,
          Enter: () => {
            // On a phone keyboard Return starts a new line and the send button sends, as in T3 Code.
            if (softwareKeyboardOpen()) return false;
            submitRef.current();
            return true;
          },
          Escape: () => escapeRef.current?.() ?? false,
        }),
      }),
    ],
    [],
  );

  const editor = useEditor(
    {
      extensions,
      content: asContent(promptToDoc(value)),
      // Tiptap's own autofocus focuses a frame after mount whatever has focus
      // by then. The Assistant mounts this after its messages load, when the
      // seller may already be in a menu or another field, so focus only when
      // nothing else has it, checked at the moment of focusing.
      autofocus: false,
      onCreate: ({ editor: instance }) => {
        const active = document.activeElement;
        if (!autoFocus || (active && active !== document.body)) return;
        instance.view.dispatch(instance.state.tr.setSelection(Selection.atEnd(instance.state.doc)));
        instance.view.focus();
      },
      editorProps: {
        // T3 Code's composer editor classes. On a phone the box rests at one line
        // (44px, a full touch target) and grows as the seller types, as the iPhone app's does.
        attributes: {
          class: "composer-tiptap -m-1 block max-h-52 min-h-19.5 max-sm:min-h-11 overflow-y-auto p-1 whitespace-pre-wrap wrap-break-word bg-transparent leading-relaxed text-foreground focus:outline-none",
          role: "textbox",
          "aria-multiline": "true",
          "aria-label": "Message",
        },
        handlePaste: (_view, event) => {
          const files = Array.from(event.clipboardData?.files ?? []);
          if (!files.length || !pasteFilesRef.current) return false;
          return pasteFilesRef.current(files);
        },
      },
      onUpdate: ({ editor: instance }) => onChange(docToPrompt(instance.getJSON() as ComposerNode)),
    },
    [extensions],
  );

  useEffect(() => {
    if (!editor || editor.isDestroyed) return;
    editorPlaceholders.set(editor, placeholder);
    // Refresh the placeholder decoration without replacing the editor during
    // an Enter keydown. Replacing it leaves the value sync with a dead view.
    editor.view.dispatch(editor.state.tr);
  }, [editor, placeholder]);

  // A send that clears the box, or a queued message put back, arrives as a new
  // value; anything the editor itself produced already matches.
  useEffect(() => {
    if (!editor || editor.isDestroyed) return;
    if (docToPrompt(editor.getJSON() as ComposerNode) === value) return;
    editor.commands.setContent(asContent(promptToDoc(value)), { emitUpdate: false });
  }, [editor, value]);

  useImperativeHandle(
    handleRef,
    () => ({
      insertCitation: (citation) => {
        if (!editor) return;
        // The quote lands at the caret, or at the end when the seller cited
        // without ever putting the caret in the box. T3 Code keeps a boundary
        // around it so the chip never fuses onto the word before it.
        const { state } = editor;
        const at = editor.isFocused ? state.selection.from : state.doc.content.size;
        const before = state.doc.textBetween(Math.max(0, at - 1), at, "\n", " ");
        const content: JSONContent[] = [];
        if (before && !/\s$/.test(before)) content.push({ type: "text", text: " " });
        content.push(asContent(citationNode(citation)), { type: "text", text: " " });
        editor.chain().focus().insertContentAt(at, content).run();
      },
      focus: () => editor?.commands.focus(),
    }),
    [editor],
  );

  return (
    <ComposerSubmitContext value={onSubmit}>
      <div className="relative flow-root font-(family-name:--font-composer,var(--font-sans)) text-(length:--font-size-prompt,var(--text-sm)) max-sm:pointer-coarse:text-(length:--font-size-prompt-touch)">
        <EditorContent editor={editor} />
      </div>
    </ComposerSubmitContext>
  );
}
