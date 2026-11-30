import { useId, useState } from 'react';
import type { Ref } from 'react';
import { DragDropProvider } from '@dnd-kit/react';
import { isSortable, useSortable } from '@dnd-kit/react/sortable';
import { ActionIcon, Text } from '@mantine/core';
import { GripVertical, X } from 'lucide-react';

interface Connection {
  id: string;
  name: string;
}

interface RowProps {
  item: Connection;
  index: number;
  editable: boolean;
  instructions: string;
  remove: () => void;
}

function SortableRow(props: RowProps) {
  const { ref, handleRef, isDragSource } = useSortable({ id: props.item.id, index: props.index });
  return <ConnectionRow {...props} rowRef={ref} handleRef={handleRef} moving={isDragSource} />;
}

function ConnectionRow({ item, index, editable, instructions, remove, rowRef, handleRef, moving }: RowProps & {
  rowRef?: Ref<HTMLLIElement>;
  handleRef?: Ref<HTMLButtonElement>;
  moving?: boolean;
}) {
  return <li ref={rowRef} className="order-item" data-moving={moving || undefined}>
    <div className="order-leading">
      {handleRef && <button ref={handleRef} type="button" className="order-grip"
        aria-label={`Переместить ${item.name}`} aria-describedby={instructions} title="Перетащить подключение">
        <GripVertical size={18} aria-hidden="true" />
      </button>}
      <span className="order-position" aria-hidden="true">{index + 1}</span>
    </div>
    <div className="order-name">
      <Text size="sm" fw={600}>{item.name}</Text>
    </div>
    {editable && <ActionIcon type="button" variant="subtle" color="gray" size={34}
      aria-label={`Убрать ${item.name}`} onClick={remove}><X size={15} /></ActionIcon>}
  </li>;
}

export function SortableConnections({ title, items, editable, onChange }: {
  title: string; items: Connection[]; editable: boolean; onChange: (inboundIds: string[]) => void;
}) {
  const instructions = useId();
  const [announcement, setAnnouncement] = useState('');
  // A static row can still have an active remove button.
  const Row = editable && items.length > 1 ? SortableRow : ConnectionRow;
  return <DragDropProvider onDragEnd={event => {
    const { source } = event.operation;
    if (!editable || event.canceled || !isSortable(source)) return;
    const from = items.findIndex(item => item.id === source.id);
    const to = source.index;
    if (from < 0 || to < 0 || to >= items.length || from === to) return;
    const next = items.map(item => item.id);
    next.splice(to, 0, next.splice(from, 1)[0]);
    onChange(next);
    setAnnouncement(`${items[from].name}, позиция ${to + 1} из ${items.length}`);
  }}>
    <ol className="order-list" aria-label={title}>
      {items.map((item, index) => <Row key={item.id} item={item} index={index}
        editable={editable} instructions={instructions}
        remove={() => onChange(items.filter(other => other.id !== item.id).map(other => other.id))} />)}
    </ol>
    <span className="visually-hidden" id={instructions}>Пробел — поднять. Стрелки вверх и вниз — переместить. Пробел — положить. Escape — отменить.</span>
    <span className="visually-hidden" role="status">{announcement}</span>
  </DragDropProvider>;
}
