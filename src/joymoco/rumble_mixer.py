from __future__ import annotations
import copy
import tkinter as tk
from tkinter import ttk, messagebox
from .rumble_library import EXTRA_PRESETS, SIDES, effect_steps, timeline, validate_effect, save_library_effect, seed_effects

class RumbleMixer(tk.Toplevel):
    DEFAULTS = EXTRA_PRESETS

    def __init__(self, parent, profile, changed, test_effect):
        super().__init__(parent)
        self.title('JoyMoCo | Haptic mixer'); self.geometry('1100x760'); self.minsize(900, 650)
        self.transient(parent); self.grab_set()
        self.profile, self.changed, self.test_effect = profile, changed, test_effect
        self.steps = []; self.loaded_id = None; self.dirty = False; self.loading = True
        seed_effects(profile, self.DEFAULTS)
        self.name = tk.StringVar(); self.category = tk.StringVar(value='Custom'); self.side = tk.StringVar(value='both')
        self.search = tk.StringVar(); self.status = tk.StringVar(value='Choose a preset or create an effect. Preview, test on your controller, then save.')
        ttk.Label(self, text='Haptic mixer', font=('Segoe UI', 20, 'bold')).pack(anchor='w', padx=18, pady=(14, 2))
        ttk.Label(self, text='1  Choose a starting point     2  Shape the pulses     3  Test and save to your library').pack(anchor='w', padx=18, pady=(0, 12))
        panes = ttk.Panedwindow(self, orient='horizontal'); panes.pack(fill='both', expand=True, padx=14)
        library = ttk.Frame(panes); edit = ttk.Frame(panes); panes.add(library, weight=1); panes.add(edit, weight=3)
        ttk.Label(library, text='Preset library', font=('Segoe UI', 11, 'bold')).pack(anchor='w')
        ttk.Entry(library, textvariable=self.search).pack(fill='x', pady=6)
        self.search.trace_add('write', lambda *_: self.refresh())
        bank = ttk.Frame(library); bank.pack(fill='both', expand=True)
        self.bank = tk.Canvas(bank, width=270, bg='#18212d', highlightthickness=0)
        scroll = ttk.Scrollbar(bank, orient='vertical', command=self.bank.yview)
        self.bank.configure(yscrollcommand=scroll.set); scroll.pack(side='right', fill='y'); self.bank.pack(fill='both', expand=True)
        self.bank.bind('<MouseWheel>', lambda e: self.bank.yview_scroll(-int(e.delta / 120), 'units'))
        self.bank.bind('<Configure>', lambda _: self.refresh())
        toolbar = ttk.Frame(edit); toolbar.pack(fill='x', padx=12)
        ttk.Button(toolbar, text='New effect', command=self.new).pack(side='left')
        ttk.Button(toolbar, text='Duplicate', command=self.duplicate).pack(side='left', padx=6)
        form = ttk.Frame(edit); form.pack(fill='x', padx=12, pady=8)
        for row, (label, var) in enumerate((('Effect name', self.name), ('Category', self.category), ('Play on', self.side))):
            ttk.Label(form, text=label).grid(row=row, column=0, sticky='w', pady=3)
            widget = ttk.Combobox(form, textvariable=var, values=SIDES) if label == 'Play on' else ttk.Entry(form, textvariable=var)
            widget.grid(row=row, column=1, sticky='ew', padx=8, pady=3)
            var.trace_add('write', self.edited)
        form.columnconfigure(1, weight=1)
        ttk.Label(edit, text='Intensity over time (command envelope, not motor frequency)', foreground='#536579').pack(anchor='w', padx=12)
        self.preview = tk.Canvas(edit, bg='#111a26', height=155, highlightthickness=0)
        self.preview.pack(fill='x', padx=12, pady=6); self.preview.bind('<Configure>', lambda _: self.draw_preview())
        self.summary = tk.StringVar(); ttk.Label(edit, textvariable=self.summary).pack(anchor='w', padx=12)
        builder = ttk.LabelFrame(edit, text='Quick pulse builder'); builder.pack(fill='x', padx=12, pady=8)
        self.builder = {k: tk.StringVar(value=v) for k,v in [('intensity','.28'),('duration_ms','38'),('pulses','1'),('gap_ms','40')]}
        for col, (key, label) in enumerate([('intensity','Intensity 0–1'),('duration_ms','Duration ms'),('pulses','Count'),('gap_ms','Gap ms')]):
            ttk.Label(builder, text=label).grid(row=0, column=col, padx=4, sticky='w')
            ttk.Entry(builder, textvariable=self.builder[key], width=11).grid(row=1, column=col, padx=4, pady=4, sticky='ew')
            builder.columnconfigure(col, weight=1)
        ttk.Button(builder, text='Build sequence', command=self.build).grid(row=2,column=0,columnspan=4,sticky='e',padx=4,pady=4)
        ttk.Label(edit, text='Sequence — select a pulse to edit its intensity, duration, gap and route.').pack(anchor='w', padx=12)
        self.tree = ttk.Treeview(edit, columns=('level','duration','gap','side'), show='headings', height=5, selectmode='browse')
        for key, label in [('level','Intensity'),('duration','Duration ms'),('gap','Gap ms'),('side','Route')]:
            self.tree.heading(key,text=label); self.tree.column(key,width=100,stretch=True)
        self.tree.pack(fill='both',expand=True,padx=12,pady=4); self.tree.bind('<<TreeviewSelect>>',self.select_step)
        fields = ttk.Frame(edit); fields.pack(fill='x',padx=12)
        self.step_vars = {k: tk.StringVar(value=v) for k,v in [('intensity','.28'),('duration_ms','38'),('gap_ms','0'),('side','inherit')]}
        for key,var in self.step_vars.items():
            w = ttk.Combobox(fields,textvariable=var,values=('inherit',)+SIDES,width=11) if key=='side' else ttk.Entry(fields,textvariable=var,width=11)
            w.pack(side='left',fill='x',expand=True,padx=2)
        actions = ttk.Frame(edit); actions.pack(fill='x',padx=12,pady=6)
        for label,command in [('Apply pulse',self.apply_step),('Add pulse',self.add_step),('Remove',self.remove_step),('Move up',lambda:self.move(-1)),('Move down',lambda:self.move(1))]:
            ttk.Button(actions,text=label,command=command).pack(side='left',padx=2)
        footer=ttk.Frame(self);footer.pack(fill='x',padx=18,pady=12)
        ttk.Label(footer,textvariable=self.status,wraplength=690).pack(side='left',fill='x',expand=True)
        ttk.Button(footer,text='Test draft',command=self.test).pack(side='left',padx=6)
        ttk.Button(footer,text='Save effect',command=self.save).pack(side='left')
        self.protocol('WM_DELETE_WINDOW', self.close)
        self.refresh(); self.load(profile['rumble_effects'][0]); self.loading=False

    def edited(self,*_):
        if not self.loading: self.dirty=True
        self.draw_preview()

    def confirm_discard(self):
        return not self.dirty or messagebox.askyesno('Unsaved effect','Discard the unsaved changes to this effect?',parent=self)

    def refresh(self):
        self.bank.delete('all'); width=max(260,self.bank.winfo_width()); y=0
        for effect in self.profile.get('rumble_effects',[]):
            if self.search.get().lower() not in (effect['id']+' '+effect.get('category','')).lower(): continue
            tag=f'card{y}'
            self.bank.create_rectangle(4,y+2,width-6,y+90,fill='#223247',outline='#36516c',tags=tag)
            self.bank.create_text(14,y+16,text=effect['id'],fill='#eef5ff',anchor='w',tags=tag)
            points,total=timeline(effect)
            for start,end,level,_ in points:
                self.bank.create_rectangle(14+start/total*(width-40),y+70-level*30,14+end/total*(width-40),y+70,fill='#55d9c0',outline='',tags=tag)
            self.bank.create_text(14,y+81,text=f"{effect.get('category','Preset')} · {total} ms · {len(points)} pulses",fill='#aebed0',anchor='w',font=('Segoe UI',8),tags=tag)
            self.bank.tag_bind(tag,'<Button-1>',lambda _,e=effect:self.choose(e)); y+=96
        self.bank.configure(scrollregion=(0,0,width,y))

    def choose(self,effect):
        if self.confirm_discard(): self.load(effect)

    def load(self,effect):
        self.loading=True; self.loaded_id=effect['id']; self.name.set(effect['id']); self.category.set(effect.get('category','Custom'));self.side.set(effect.get('side','both'))
        self.steps=copy.deepcopy(effect.get('steps') or effect_steps(effect))
        if not effect.get('steps'):
            for step in self.steps: step.pop('side',None)
        self.refresh_steps(); self.loading=False; self.dirty=False
        self.status.set('Edit individual pulses, or use the quick builder to replace the sequence.')

    def new(self):
        if self.confirm_discard():
            self.load(dict(id='new-effect',intensity=.28,duration_ms=38,side='both'));self.loaded_id=None;self.dirty=True

    def duplicate(self):
        self.name.set(self.name.get()+'-copy');self.loaded_id=None;self.dirty=True

    def effect(self):
        return validate_effect(dict(id=self.name.get().strip(),category=self.category.get().strip() or 'Custom',side=self.side.get(),steps=copy.deepcopy(self.steps)))

    def draw_preview(self):
        if not hasattr(self,'preview'):return
        c=self.preview;c.delete('all');w=max(c.winfo_width(),300);h=155
        try: points,total=timeline(dict(steps=self.steps,side=self.side.get()))
        except (ValueError,KeyError):return
        for level in (0,.5,1):
            y=118-level*92;c.create_line(40,y,w-12,y,fill='#304256');c.create_text(32,y,text=f'{level:g}',fill='#b3c3d4',anchor='e')
        for start,end,level,side in points:
            x=40+start/total*(w-55);right=40+end/total*(w-55)
            c.create_rectangle(x,118-level*92,right,118,fill='#55d9c0',outline='#8ef1dd')
        c.create_text(40,140,text='0 ms',fill='#b3c3d4',anchor='w');c.create_text(w-12,140,text=f'{total} ms',fill='#b3c3d4',anchor='e')
        if hasattr(self,'summary'):self.summary.set(f'{len(points)} pulses  ·  {total} ms  ·  Peak {max((p[2] for p in points),default=0):.0%}')

    def refresh_steps(self,selected=0):
        self.tree.delete(*self.tree.get_children())
        for i,s in enumerate(self.steps):self.tree.insert('', 'end',iid=str(i),values=(s['intensity'],s['duration_ms'],s.get('gap_ms',0),s.get('side','inherit')))
        if self.steps:self.tree.selection_set(str(min(selected,len(self.steps)-1)))
        self.draw_preview()

    def select_step(self,_=None):
        ids=self.tree.selection()
        if not ids:return
        s=self.steps[int(ids[0])]
        for key,var in self.step_vars.items():var.set(str(s.get(key,'inherit' if key=='side' else 0)))

    def parse_step(self):
        s=dict(intensity=float(self.step_vars['intensity'].get()),duration_ms=int(self.step_vars['duration_ms'].get()),gap_ms=int(self.step_vars['gap_ms'].get()))
        if self.step_vars['side'].get()!='inherit':s['side']=self.step_vars['side'].get()
        validate_effect(dict(id='draft',side=self.side.get(),steps=[s]));return s

    def apply_step(self):
        try:
            ids=self.tree.selection()
            if ids:self.steps[int(ids[0])]=self.parse_step();self.dirty=True;self.refresh_steps(int(ids[0]))
        except ValueError as e:self.error(e)

    def add_step(self):
        try:
            if len(self.steps)>=32:raise ValueError('Use at most 32 pulses.')
            self.steps.append(self.parse_step());self.dirty=True;self.refresh_steps(len(self.steps)-1)
        except ValueError as e:self.error(e)

    def remove_step(self):
        ids=self.tree.selection()
        if ids and len(self.steps)>1:self.steps.pop(int(ids[0]));self.dirty=True;self.refresh_steps()

    def move(self,direction):
        ids=self.tree.selection()
        if not ids:return
        i=int(ids[0]);j=i+direction
        if 0<=j<len(self.steps):self.steps[i],self.steps[j]=self.steps[j],self.steps[i];self.dirty=True;self.refresh_steps(j)

    def build(self):
        try:
            e=dict(id='draft',side=self.side.get(),intensity=float(self.builder['intensity'].get()),**{k:int(v.get()) for k,v in self.builder.items() if k!='intensity'})
            validate_effect(e);self.steps=effect_steps(e)
            for s in self.steps:s.pop('side',None)
            self.dirty=True;self.refresh_steps()
        except ValueError as e:self.error(e)

    def error(self,e):messagebox.showerror('Invalid effect',str(e),parent=self)

    def test(self):
        try:self.test_effect(self.effect());self.status.set('Playing draft. Actual feel depends on the controller and global rumble strength.')
        except (ValueError,OSError) as e:self.error(e)

    def save(self):
        try:
            effect=self.effect()
            if effect['id']!=self.loaded_id and any(e['id']==effect['id'] for e in self.profile['rumble_effects']):
                raise ValueError('That name already exists. Choose a unique name or open the existing preset to edit it.')
            save_library_effect(effect)
            effects=self.profile['rumble_effects'];effects[:]=[e for e in effects if e['id']!=effect['id']];effects.append(effect)
            self.changed();self.refresh();self.load(effect)
            self.status.set('Saved to your shared library. JoyMoCo’s rumble options are updated; save your profile to retain its assignments.')
        except (ValueError,OSError) as e:self.error(e)

    def close(self):
        if self.confirm_discard():self.destroy()
