# src/calibration/calibration_pipeline.py
from datetime import datetime
from typing import Dict, List, Tuple
import numpy as np
from src.models.svi import SVIVolSurface, SVISlice
from src.fitting.market_iv_processor import MarketIVProcessor
from src.fitting.svi_fitting import SVICalibrator

class CalibrationPipeline:
    """完整的SVIlice拟合流程"""
    
    def __init__(self, as_of: datetime):
        self.as_of = as_of
        self.iv_processor = MarketIVProcessor(as_of)
        self.calibrator = SVICalibrator(verbose=True)
    
    def calibrate_surface(
        self,
        option_quotes: List[Dict],
        forwards: Dict[datetime, float],
        spot: float,
        min_quotes_per_expiry: int = 5
    ) -> SVIVolSurface:
        """
        完整的拟合流程：
        1. 使用Jackel从价格提取IV
        2. 对每个到期日拟合SVI参数
        3. 构建完整的曲面
        """
        
        # 步骤1：提取市场IV
        market_ivs_by_expiry = self.iv_processor.compute_market_ivs(option_quotes, forwards)
        
        
        # 过滤掉数据点太少的到期日
        filtered = {
            expiry: ivs for expiry, ivs in market_ivs_by_expiry.items()
            if len(ivs) >= min_quotes_per_expiry
        }
        
        if len(filtered) < 2:
            raise ValueError(f"Need at least 2 expiries with sufficient data, got {len(filtered)}")
        
        # 步骤2：对每个到期日拟合SVI
        slices = {}
        for expiry, iv_points in filtered.items():
            tau = (expiry - self.as_of).days / 365.25
            forward = forwards[expiry]
            
            #print(f"Calibrating expiry {expiry.strftime('%Y-%m-%d')} with {len(iv_points)} points...")
            
            try:
                slice_svi = self.calibrator.calibrate_slice(
                    market_ivs=iv_points,
                    tau=tau,
                    forward=forward
                )
                slices[expiry] = slice_svi
                
                # 打印拟合质量
                self._print_fit_quality(slice_svi, iv_points)
                
            except Exception as e:
                print(f"Failed to calibrate expiry {expiry}: {e}")
                continue
        
        if not slices:
            raise RuntimeError("No slices could be calibrated")
        
        # 步骤3：构建曲面
        surface = SVIVolSurface(
            underlying=option_quotes[0].get('underlying', 'UNKNOWN'),
            as_of=self.as_of,
            slices=slices,
            extrapolate='flat'
        )
        
        return surface
    
    def _print_fit_quality(self, slice_svi: SVISlice, market_ivs: List[Tuple[float, float]]):
        """计算并打印拟合质量"""
        ks = np.array([point[0] for point in market_ivs])
        market_ivs_arr = np.array([point[1] for point in market_ivs])
        
        model_ivs = slice_svi.vol_vectorized(ks)
        
        errors = model_ivs - market_ivs_arr
        mae = np.mean(np.abs(errors))
        rmse = np.sqrt(np.mean(errors ** 2))
        
        print(f"  Fit quality: MAE = {mae:.4f}, RMSE = {rmse:.4f}")

    