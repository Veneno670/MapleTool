"""Causal recurring-scene evidence, independent of the selected target path.

History contains images, never annotations or tracked-position masks. Matching
the recurring background suppresses scene-attached decoys. Novelty is positive
evidence only when registration and background agreement are both sufficient.
"""
from copy import copy
import cv2
import numpy as np


class SceneIdentity:
    def __init__(self):
        self.bank=[];self.last_store=-100.;self.residual=None;self.valid=None
        self.quality=100.;self.references=[];self.candidates=[];self.recent=[]

    def clone(self):
        other=copy(self);other.bank=list(self.bank);other.recent=list(self.recent)
        return other

    @staticmethod
    def excluded(image):
        hsv=cv2.cvtColor(image,cv2.COLOR_BGR2HSV)
        white=(hsv[:,:,1]<55)&(hsv[:,:,2]>190)
        colored=(hsv[:,:,0]>=32)&(hsv[:,:,0]<=125)&(hsv[:,:,1]>=50)&(hsv[:,:,2]>=90)
        excluded=cv2.dilate((white|colored).astype(np.uint8),np.ones((9,9),np.uint8))
        excluded[:12]=1;excluded[-15:]=1;excluded[:,:10]=1;excluded[:,-10:]=1
        return excluded

    @staticmethod
    def register(reference,current):
        h,w=current.shape;shifts=[]
        for y in np.linspace(35,h-35,3).astype(int):
            for x in np.linspace(35,w-35,5).astype(int):
                a=reference[y-12:y+12,x-12:x+12]
                b=current[y-24:y+24,x-24:x+24]
                _,score,_,loc=cv2.minMaxLoc(cv2.matchTemplate(b,a,cv2.TM_CCOEFF_NORMED))
                if score>.8:shifts.append((loc[0]-12,loc[1]-12))
        if len(shifts)<5:return None
        shifts=np.asarray(shifts);dist=np.linalg.norm(shifts[:,None]-shifts[None,:],axis=2)
        support=dist[np.argmax((dist<2).sum(axis=1))]<2
        if support.sum()<5:return None
        return np.median(shifts[support],axis=0)

    def update(self,image,timestamp,radius):
        gray=cv2.cvtColor(image,cv2.COLOR_BGR2GRAY);excluded=self.excluded(image)
        thumb=cv2.resize(gray,(64,40)).astype(np.float32)
        thumb_mask=cv2.resize(excluded,(64,40),interpolation=cv2.INTER_NEAREST)>0
        motion=None
        recent=sorted(self.recent,key=lambda entry:abs(timestamp-entry[0]-.035))
        for t,ref,mask in recent:
            # A small target can move while whole-image mean difference stays
            # tiny. Require localized changed pixels instead of global activity.
            if np.count_nonzero(cv2.absdiff(gray,ref)>8)<max(16,gray.size*.0005):continue
            shift=self.register(ref,gray)
            if shift is None:break
            h,w=gray.shape;matrix=np.float32([[1,0,shift[0]],[0,1,shift[1]]])
            warped=cv2.warpAffine(ref,matrix,(w,h))
            ex=(cv2.warpAffine(mask,matrix,(w,h),borderValue=1)>0)|(excluded>0)
            motion=cv2.absdiff(gray,warped).astype(np.float32)
            noise=float(np.percentile(motion[~ex],60)) if (~ex).any() else 10.
            motion=np.maximum(motion-max(5.,noise*1.5),0.);motion[ex]=0.
            motion=cv2.GaussianBlur(motion,(9,9),2.)
            break
        old=[entry for entry in self.bank if .7<=timestamp-entry[0]<=14.]
        self.candidates=[];self.residual=None;self.quality=100.;self.references=[]
        if len(old)>=3:
            thumbs=np.asarray([entry[3] for entry in old]);valid=~(np.asarray([entry[4] for entry in old])|thumb_mask)
            loss=(np.minimum(abs(thumbs-thumb),35)*valid).sum((1,2))/np.maximum(1,valid.sum((1,2)))
            chosen=[]
            for index in np.argsort(loss):
                entry=old[index]
                if all(abs(entry[0]-other[0])>.45 for other in chosen):chosen.append(entry)
                if len(chosen)>=3:break
            maps=[];valids=[];qualities=[]
            h,w=gray.shape
            for t,ref,mask,_,_ in chosen:
                shift=self.register(ref,gray)
                if shift is None:continue
                matrix=np.float32([[1,0,shift[0]],[0,1,shift[1]]])
                warped=cv2.warpAffine(ref,matrix,(w,h))
                ex=(cv2.warpAffine(mask,matrix,(w,h),borderValue=1)>0)|(excluded>0)
                residual=cv2.absdiff(gray,warped).astype(np.float32)
                quality=float(np.percentile(residual[~ex],60)) if (~ex).sum()>w*h*.4 else 100.
                residual[ex]=255.;maps.append(residual);valids.append(~ex);qualities.append(quality);self.references.append(t)
            if maps:
                best=int(np.argmin(qualities));self.quality=qualities[best]
                # An unobserved patch is unknown, not foreground. In particular,
                # fading white digits/target in a reference must not become peaks.
                self.valid=valids[best]
                self.residual=np.minimum.reduce(maps);self.residual[~self.valid]=0.
                energy=np.maximum(self.residual-max(5.,self.quality*1.5),0.)
                if motion is not None:energy*=np.clip(motion/15.,0.,1.)
                else:energy[:]=0.
                size=max(9,round(radius*1.25)|1)
                score=cv2.GaussianBlur(energy,(size,size),max(3.,radius*.3))
                score[~self.valid]=0.
                work=score.copy()
                for i in range(8):
                    _,value,_,location=cv2.minMaxLoc(work)
                    if value<2.:break
                    x,y=location;rr=max(5,round(radius))
                    # Pool neighboring lobes into one object-center proposal.
                    y0=max(0,y-rr);y1=min(h,y+rr+1);x0=max(0,x-rr);x1=min(w,x+rr+1)
                    yy,xx=np.mgrid[y0:y1,x0:x1]
                    weights=energy[y0:y1,x0:x1]*np.exp(-((xx-x)**2+(yy-y)**2)/max(1.,radius**2))
                    mass=float(weights.sum())
                    position=np.array([(weights*xx).sum()/mass,(weights*yy).sum()/mass]) if mass>0 else np.array([x,y],float)
                    self.candidates.append(dict(position=position,novelty=float(value),quality=self.quality))
                    cv2.circle(work,(x,y),rr,0.,-1)
        if timestamp-self.last_store>=.065-1e-6:
            self.bank=[entry for entry in self.bank if timestamp-entry[0]<=14.]
            self.bank.append((timestamp,gray,excluded,thumb,thumb_mask));self.last_store=timestamp
        self.recent=[entry for entry in self.recent if timestamp-entry[0]<.15]+[(timestamp,gray,excluded)]
        return self.candidates
