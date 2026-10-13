"""Experimental scale tracker with independent recurring-scene identity evidence."""
from copy import copy
import cv2
import numpy as np
from .baseline_tracker import CausalShapeTracker as Baseline
from .guarded_tracker import CausalShapeTracker as Guarded
from .scale_tracker_v3 import CausalShapeTracker as Scale
from .scene_identity import SceneIdentity


class IdentitySelector:
    def __init__(self):
        self.position=None;self.velocity=np.zeros(2);self.last=None
        self.pending=None;self.pending_since=None;self.last_confirmed=-100.

    def clone(self):
        other=copy(self)
        for key in ('position','velocity','pending'):
            value=getattr(self,key);setattr(other,key,None if value is None else value.copy())
        return other

    def update(self,candidates,quality,timestamp,anchor,radius):
        dt=min(.1,max(.001,timestamp-self.last)) if self.last is not None else 1/30
        self.last=timestamp
        candidates=[dict(c) for c in candidates]
        prediction=self.position+self.velocity*dt if self.position is not None else np.asarray(anchor,float)
        for c in candidates:
            distance=np.linalg.norm(c['position']-prediction)
            # Continuity selects among independently supported measurements. It
            # cannot create identity evidence or override a failed scene match.
            # An unverified baseline anchor gets no continuity bonus. Otherwise
            # a false incumbent can suppress the very evidence that could recover.
            c['score']=c['novelty'] if self.position is None else c['novelty']*(.4+.6*np.exp(-.5*(distance/max(radius,1.))**2))
        valid=quality<=6.
        eligible=[c for c in candidates if valid and c['novelty']>=8.]
        best=max(eligible,key=lambda c:c['score']) if eligible else None
        selected=None;mode='UNCONFIRMED';confidence=.3
        if best is not None:
            p=best['position']
            continuous=self.position is not None and np.linalg.norm(p-prediction)<radius*1.6 and timestamp-self.last_confirmed<=.25
            if continuous:
                selected=p;mode='IDENTITY';self.pending=None
            else:
                if self.pending is None or np.linalg.norm(p-self.pending)>radius:
                    self.pending=p.copy();self.pending_since=timestamp
                else:self.pending=p.copy()
                if timestamp-self.pending_since>=.16:
                    selected=p;mode='REACQUIRED';self.pending=None
            if selected is not None:
                if mode=='IDENTITY':
                    residual=selected-prediction
                    alpha=-np.expm1(-2*dt/.09);beta=(-np.expm1(-dt/.09))**2
                    self.position=prediction+alpha*residual
                    self.velocity=self.velocity+beta*residual/dt
                    speed=np.linalg.norm(self.velocity)
                    if speed>600:self.velocity*=600/speed
                else:self.position=selected.copy();self.velocity=np.zeros(2)
                self.last_confirmed=timestamp
                confidence=float(np.clip(.5+(best['novelty']-8)/30.,.5,.85))
        else:self.pending=None;self.pending_since=None
        if selected is None and self.position is not None and timestamp-self.last_confirmed<=.15:
            self.position=prediction;mode='COAST';confidence=.3
        elif selected is None:self.position=None;self.velocity=np.zeros(2)
        return self.position,confidence,mode,candidates,best


class IdentityCore(Baseline):
    def __init__(self,config=None,observe_only=False):
        super().__init__(config);self.observe_only=observe_only;self._reset_identity()
    def _reset_identity(self):
        self.scene=SceneIdentity();self.selector=IdentitySelector();self.diagnostics={}
        self.identity_result=None;self.identity_time=-100.;self.identity_scale=.5
        self.taken_over=False
    def reset(self):super().reset();self._reset_identity()
    def update(self,frame,timestamp=None):
        self.scene=self.scene.clone();self.selector=self.selector.clone()
        self.identity_result=None
        return super().update(frame,timestamp)
    def _observe_frame(self,crop,timestamp):
        if self.is_circle:return
        # Run evidence at at most 30 Hz, using actual elapsed seconds throughout.
        if timestamp-self.identity_time<1/30-1e-6:return
        self.identity_time=timestamp
        s=self.identity_scale
        image=cv2.resize(crop,None,fx=s,fy=s,interpolation=cv2.INTER_AREA)
        candidates=self.scene.update(image,timestamp,self.target_radius*s)
        if not self.pre_game_finished:return
        p,confidence,mode,ranked,best=self.selector.update(candidates,self.scene.quality,timestamp,self.position*s,self.target_radius*s)
        self.identity_result=(None if p is None else p/s,confidence)
        if not self.taken_over and p is not None and best is not None:
            distance=np.linalg.norm(p-self.position*s)
            nearby=max((c['novelty'] for c in candidates if np.linalg.norm(c['position']-self.position*s)<self.target_radius*s*1.5),default=0.)
            if distance>self.target_radius*s*1.8 and best['novelty']>max(8.,nearby*1.8):self.taken_over=True
        chosen=next((i for i,c in enumerate(ranked) if best is not None and np.array_equal(c['position'],best['position'])),None)
        self.diagnostics=dict(mode=mode if self.taken_over else 'BASELINE',confidence=confidence if self.taken_over else None,evidence_confidence=confidence,candidate_id=chosen if self.taken_over and mode in ('IDENTITY','REACQUIRED') else None,provisional_id=chosen,taken_over=self.taken_over,scene_quality=self.scene.quality,reference_times=self.scene.references,
            candidates=[dict(id=i,x=float(c['position'][0]/s),y=float(c['position'][1]/s),score=c['score'],novelty=c['novelty'],orbit=0.,identity_evidence=self.scene.quality<=6 and c['novelty']>=8) for i,c in enumerate(ranked)])
    def _refine_observation(self,confidence,timestamp):
        if self.is_circle or self.observe_only or not self.pre_game_finished or not self.taken_over:return confidence
        if self.identity_result is not None:
            p,c=self.identity_result
            if p is not None:
                self.position=p.astype(np.float32)
                dt=float(np.clip(timestamp-getattr(self,'_identity_output_time',timestamp-1/30),.001,.1))
                self.velocity=(self.selector.velocity/self.identity_scale*dt).astype(np.float32)
                self._identity_output_time=timestamp;self.prev_confidence=c
                return c
        elif self.selector.position is not None and timestamp-self.selector.last_confirmed<=.15:
            dt=timestamp-self.selector.last
            self.position=((self.selector.position+self.selector.velocity*dt)/self.identity_scale).astype(np.float32)
            return min(confidence,.5)
        return confidence


class CausalShapeTracker(Scale):
    def __init__(self,config=None,observe_only=False):
        self.observe_only=observe_only
        super().__init__(config,guarded_factory=lambda c:Guarded(c,engine_factory=lambda cfg:IdentityCore(cfg,self.observe_only)))
    def reset(self):self.__init__(self.config,self.observe_only)
