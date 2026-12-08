import copy, math
import tkinter as tk
from tkinter import ttk, messagebox
from .rig import GAMEPAD_RIG_AXES, GAMEPAD_RIG_BUTTONS, GAMEPAD_RIG_WILDCARD, XBOX_BUTTONS, axis_specs

AXES = ('left_x','left_y','right_x','right_y','left_trigger','right_trigger')

class RigMapper(ttk.Frame):
    def __init__(self,parent,profile,changed,catalog):
        super().__init__(parent);self.profile=profile;self.changed=changed;self.catalog=catalog;self.selected=None
        top=ttk.Frame(self);top.pack(fill='x',padx=10,pady=8)
        self.enabled=tk.BooleanVar();self.merge=tk.BooleanVar()
        ttk.Checkbutton(top,text='Enable rig',variable=self.enabled,command=self.apply_options).pack(side='left')
        ttk.Checkbutton(top,text='Combine with Joy-Con output',variable=self.merge,command=self.apply_options).pack(side='left',padx=16)
        ttk.Label(self,text='Map wheel, pedals, HOTAS and custom HID controls to one Xbox controller. Changes apply live; Save the profile to keep them. '
            'A handheld Xbox pad appears as "gamepad:<serial>" (or use "'+GAMEPAD_RIG_WILDCARD+'" for any pad): axes 1-6 are '
            +', '.join(GAMEPAD_RIG_AXES)+'; buttons 1-'+str(len(GAMEPAD_RIG_BUTTONS))+' are '+', '.join(GAMEPAD_RIG_BUTTONS)+'; hat 1 is the D-pad. '
            'Several devices may share one Xbox axis (wheel + stick); the larger deflection wins.',wraplength=1050).pack(anchor='w',padx=10)
        tuning=ttk.LabelFrame(self,text='Steering response — Xbox left stick X');tuning.pack(fill='x',padx=10,pady=8)
        self.limit=tk.BooleanVar();self.tuning={k:tk.StringVar() for k in ('wheel_range_degrees','max_angle_degrees','deadzone','curve')}
        ttk.Checkbutton(tuning,text='Use steering-angle limit',variable=self.limit).grid(row=0,column=0,columnspan=2,sticky='w',padx=6,pady=4)
        for i,(key,label) in enumerate((('wheel_range_degrees','Hardware total travel °'),('max_angle_degrees','Full Xbox steering at ±°'),('deadzone','Deadzone 0–0.5'),('curve','Curve (1 linear; >1 softer center)'))):
            ttk.Label(tuning,text=label).grid(row=1,column=i,sticky='w',padx=6)
            ttk.Entry(tuning,textvariable=self.tuning[key],width=18).grid(row=2,column=i,sticky='ew',padx=6,pady=4);tuning.columnconfigure(i,weight=1)
        ttk.Button(tuning,text='Apply steering',command=self.apply_steering).grid(row=2,column=4,padx=6)
        ttk.Label(tuning,text='Hardware travel must match G HUB (e.g. 900°). ±45° means 90° total hand movement; it does not set a physical stop.',wraplength=1050).grid(row=3,column=0,columnspan=5,sticky='w',padx=6,pady=4)
        table=ttk.Frame(self);table.pack(fill='both',expand=True,padx=10)
        self.tree=ttk.Treeview(table,columns=('kind','device','input','output'),show='headings',height=8,selectmode='browse')
        for key,label,width in [('kind','Type',75),('device','Physical device',370),('input','Input (numbered from 1)',180),('output','Xbox output',180)]:
            self.tree.heading(key,text=label);self.tree.column(key,width=width)
        self.tree.grid(row=0,column=0,sticky='nsew');table.columnconfigure(0,weight=1);table.rowconfigure(0,weight=1)
        sy=ttk.Scrollbar(table,orient='vertical',command=self.tree.yview);sy.grid(row=0,column=1,sticky='ns')
        sx=ttk.Scrollbar(table,orient='horizontal',command=self.tree.xview);sx.grid(row=1,column=0,sticky='ew');self.tree.configure(yscrollcommand=sy.set,xscrollcommand=sx.set)
        self.tree.bind('<<TreeviewSelect>>',self.load)
        form=ttk.LabelFrame(self,text='Selected mapping / new mapping');form.pack(fill='x',padx=10,pady=8)
        self.values={k:tk.StringVar() for k in ('kind','device','input','output','min','center','max','released','pressed','deadzone','curve')};self.invert=tk.BooleanVar();self.pedal_to_stick=tk.BooleanVar()
        fields=(('kind','Type',('Axis','Button','Hat')),('device','Device',()),('input','Input number',None),('output','Xbox output',AXES+XBOX_BUTTONS+('dpad',)))
        for col,(key,label,choices) in enumerate(fields):
            ttk.Label(form,text=label).grid(row=0,column=col,sticky='w',padx=5)
            widget=ttk.Entry(form,textvariable=self.values[key],width=12) if choices is None else ttk.Combobox(form,textvariable=self.values[key],values=choices,width=18,state='readonly' if key=='kind' else 'normal')
            widget.grid(row=1,column=col,sticky='ew',padx=5,pady=3);form.columnconfigure(col,weight=1)
            if key=='device':self.devices_box=widget;widget.configure(postcommand=self.update_devices)
        numeric=ttk.Frame(form);numeric.grid(row=2,column=0,columnspan=4,sticky='ew')
        for col,(key,label) in enumerate((('min','Raw min'),('center','Center'),('max','Raw max'),('released','Pedal released'),('pressed','Pedal pressed'),('deadzone','Deadzone'),('curve','Curve'))):
            ttk.Label(numeric,text=label).grid(row=0,column=col,sticky='w',padx=4)
            ttk.Entry(numeric,textvariable=self.values[key],width=11).grid(row=1,column=col,sticky='ew',padx=4);numeric.columnconfigure(col,weight=1)
        bar=ttk.Frame(form);bar.grid(row=3,column=0,columnspan=4,sticky='ew',pady=6)
        ttk.Checkbutton(bar,text='Invert axis / pedal',variable=self.invert).pack(side='left',padx=5)
        ttk.Checkbutton(bar,text='Clutch / half-axis (released = 50%)',variable=self.pedal_to_stick).pack(side='left',padx=5)
        for label,command in [('New',self.new),('Apply mapping',self.apply_mapping),('Delete selected',self.delete)]:ttk.Button(bar,text=label,command=command).pack(side='right',padx=5)
        ttk.Label(form, text="Half-axis applies to stick outputs: released = center (50%), pressed = one end (100%). "
            "Invert changes the pressed end to 0%, while released stays centered. Use Pedal released / pressed for raw calibration.",
            wraplength=980).grid(row=4,column=0,columnspan=4,sticky='w',padx=5,pady=(0,6))
        self.status=tk.StringVar();ttk.Label(self,textvariable=self.status,wraplength=1050).pack(anchor='w',padx=10,pady=(0,8))
        self.refresh();self.new()

    def update_devices(self):
        keys=set(self.catalog().keys())|{GAMEPAD_RIG_WILDCARD}
        config=self.profile.get('rig',{})
        keys.update(s.get('device','') for specs in config.get('axes',{}).values() for s in axis_specs(specs))
        keys.update(s.get('device','') for s in config.get('buttons',[])+config.get('hats',[]))
        self.devices_box.configure(values=tuple(sorted(keys-{''})))

    @staticmethod
    def _steering(config):
        # The steering tuning panel edits the wheel's left_x source, not a handheld pad's stick sharing that axis.
        specs=axis_specs(config.get('axes',{}).get('left_x'))
        return next((s for s in specs if not str(s.get('device','')).startswith('gamepad:')),specs[0] if specs else None)

    def refresh(self):
        config=self.profile.get('rig',{});self.enabled.set(config.get('enabled',False));self.merge.set(config.get('merge_with_joycons',False))
        steering=self._steering(config) or {}
        self.limit.set('max_angle_degrees' in steering)
        for key,default in [('wheel_range_degrees',900),('max_angle_degrees',45),('deadzone',.015),('curve',1.3)]:self.tuning[key].set(str(steering.get(key,default)))
        self.tree.delete(*self.tree.get_children());self.rows={}
        for output,specs in config.get('axes',{}).items():
            for i,spec in enumerate(axis_specs(specs)):
                iid=f'axis:{output}:{i}';self.rows[iid]=('Axis',(output,i),spec);self.tree.insert('','end',iid=iid,values=('Axis',spec.get('device'),int(spec.get('axis',0))+1,output + (' [half-axis]' if spec.get('pedal_to_stick') else '')))
        for i,spec in enumerate(config.get('buttons',[])):
            iid='button:'+str(i);self.rows[iid]=('Button',i,spec);self.tree.insert('','end',iid=iid,values=('Button',spec.get('device'),int(spec.get('button',0))+1,spec.get('target')))
        for i,spec in enumerate(config.get('hats',[])):
            iid='hat:'+str(i);self.rows[iid]=('Hat',i,spec);self.tree.insert('','end',iid=iid,values=('Hat',spec.get('device'),int(spec.get('hat',0))+1,'dpad'))
        self.selected=None;self.update_devices()
        self.status.set(f'{len(self.rows)} rig mappings loaded. Axis numbers here start at 1. Ignored/unmapped device inputs are not forwarded.')

    def notify(self):
        self.changed();self.refresh()

    def apply_options(self):
        config=self.profile.setdefault('rig',{});config['enabled']=self.enabled.get();config['merge_with_joycons']=self.merge.get();self.notify()

    def apply_steering(self):
        try:
            values={k:float(v.get()) for k,v in self.tuning.items()}
            if not all(math.isfinite(x) for x in values.values()):raise ValueError('Use finite numbers.')
            if not 0<=values['deadzone']<=.5 or not .1<=values['curve']<=5:raise ValueError('Deadzone: 0–0.5; curve: 0.1–5.')
            if self.limit.get() and not 0<values['max_angle_degrees']<=values['wheel_range_degrees']/2:raise ValueError('Maximum angle must be positive and no greater than half the hardware travel.')
            steering=self._steering(self.profile.get('rig',{}))
            if steering is None:raise ValueError('Add a steering axis mapped to left_x first.')
            steering.update(deadzone=values['deadzone'],curve=values['curve'])
            if self.limit.get():steering.update(wheel_range_degrees=values['wheel_range_degrees'],max_angle_degrees=values['max_angle_degrees'])
            else:steering.pop('wheel_range_degrees',None);steering.pop('max_angle_degrees',None)
            self.notify()
        except ValueError as e:self.error(e)

    def new(self):
        self.selected=None
        defaults=dict(kind='Button',device='',input='1',output='a',min='-32768',center='0',max='32767',released='-32768',pressed='32767',deadzone='.02',curve='1')
        for k,v in defaults.items():self.values[k].set(v)
        self.invert.set(False);self.pedal_to_stick.set(False)

    def load(self,event=None):
        ids=self.tree.selection()
        if not ids or ids[0] not in self.rows:return
        kind,key,spec=self.rows[ids[0]];self.new();self.selected=(kind,key)
        self.values['kind'].set(kind);self.values['device'].set(spec.get('device',''))
        self.values['input'].set(str(int(spec.get({'Axis':'axis','Button':'button','Hat':'hat'}[kind],0))+1))
        self.values['output'].set(key[0] if kind=='Axis' else spec.get('target','dpad'))
        for k in ('min','center','max','released','pressed','deadzone','curve'):
            if k in spec:self.values[k].set(str(spec[k]))
        self.invert.set(spec.get('invert',False));self.pedal_to_stick.set(spec.get('pedal_to_stick',False))

    def apply_mapping(self):
        try:
            kind=self.values['kind'].get();device=self.values['device'].get().strip();number=int(self.values['input'].get())-1;target=self.values['output'].get()
            if kind not in ('Axis','Button','Hat') or not device or number<0:raise ValueError('Choose a type, device and input number of 1 or higher.')
            expected=AXES if kind=='Axis' else XBOX_BUTTONS+('left_trigger','right_trigger') if kind=='Button' else ('dpad',)
            if target not in expected:raise ValueError('Choose an Xbox output appropriate for the selected input type.')
            old=self.profile.get('rig',{});config=copy.deepcopy(old)
            # Preserve extra calibration fields when editing an existing axis.
            editing=self.selected if self.selected and self.selected[0]=='Axis' and kind=='Axis' else None
            spec=copy.deepcopy(axis_specs(old.get('axes',{}).get(editing[1][0]))[editing[1][1]]) if editing else {}
            spec.update(device=device);spec[{'Axis':'axis','Button':'button','Hat':'hat'}[kind]]=number
            if kind=='Axis':
                values={k:float(self.values[k].get()) for k in ('min','center','max','released','pressed','deadzone','curve')}
                if not all(math.isfinite(v) for v in values.values()):raise ValueError('Use finite numbers.')
                if not 0<=values['deadzone']<=.5 or not .1<=values['curve']<=5:raise ValueError('Check deadzone and curve bounds.')
                if target.endswith('trigger') or self.pedal_to_stick.get():
                    if values['released']==values['pressed']:raise ValueError('Released and pressed values must differ.')
                    spec.update({k:values[k] for k in ('released','pressed','deadzone')})
                else:
                    if not values['min']<values['center']<values['max']:raise ValueError('Raw min < center < raw max is required.')
                    spec.update({k:values[k] for k in ('min','center','max','deadzone','curve')})
                spec['invert']=self.invert.get()
                if self.pedal_to_stick.get() and not target.endswith('trigger'):spec['pedal_to_stick']=True
                else:spec.pop('pedal_to_stick',None)
                others=[s for i,s in enumerate(axis_specs(config.get('axes',{}).get(target))) if not (editing and editing[1]==(target,i))]
                if any(s.get('device')==device for s in others):raise ValueError('That device already drives this Xbox axis; select that row to edit it.')
            elif kind=='Button':spec['target']=target
            self.remove_from(config)
            if kind=='Axis':
                # A second device on the same output (handheld pad stick beside the wheel) becomes a list.
                specs=axis_specs(config.get('axes',{}).get(target))+[spec]
                config.setdefault('axes',{})[target]=specs[0] if len(specs)==1 else specs
            else:config.setdefault('buttons' if kind=='Button' else 'hats',[]).append(spec)
            self.profile['rig']=config;self.notify()
        except ValueError as e:self.error(e)

    def remove_from(self,config):
        if not self.selected:return
        kind,key=self.selected
        if kind=='Axis':
            target,i=key;specs=axis_specs(config.get('axes',{}).get(target))
            if 0<=i<len(specs):specs.pop(i)
            if not specs:config.get('axes',{}).pop(target,None)
            else:config['axes'][target]=specs[0] if len(specs)==1 else specs
        else:config.get('buttons' if kind=='Button' else 'hats',[]).pop(key)

    def delete(self):
        if self.selected and messagebox.askyesno('Delete mapping','Remove this selected rig mapping?',parent=self):
            self.remove_from(self.profile.setdefault('rig',{}));self.notify();self.new()

    def error(self,e):messagebox.showerror('Invalid rig mapping',str(e),parent=self)
