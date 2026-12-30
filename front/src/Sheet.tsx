import { ArrowLeft } from 'lucide-react';
import type { ReactNode } from 'react';

/** 打开一条记录后的整页：左上角回列表，内容占满，不和列表挤在一起。 */
export function Sheet({ back, wide, onBack, children }: { back: string; /** 和列表一样宽；填表单的页面不用，太长的输入框不好填 */ wide?: boolean; onBack: () => void; children: ReactNode }) {
  return (
    <div className={`sheet${wide ? ' wide' : ''}`}>
      <button type="button" className="sheet-back" onClick={onBack}><ArrowLeft size={15} aria-hidden="true" />{back}</button>
      {children}
    </div>
  );
}
