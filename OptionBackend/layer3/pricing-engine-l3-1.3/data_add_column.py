from src.fitting.fitting_pipeline import CalibrationPipeline
from src.data.forward_calculator import ForwardCalculator
from src.data.parquet_reader import ParquetReader
from datetime import date, datetime, timedelta,timezone
from src.data.rate_provider import RateProvider
from src.data.options_chain import OptionChainExtractor
from src.fitting.surfacefix import SVISurfaceRepairer
from src.core.instrument import VanillaOption
import pandas as pd
from src.core.instrument import OptionType
import numpy as np
import matplotlib.pyplot as plt
from mpl_toolkits.mplot3d import Axes3D
from matplotlib import cm
from datetime import datetime
import pandas as pd
from src.core.instrument import OptionType
from src.models.black76 import Black76AnalyticEngine
import os
from pathlib import Path
from lets_be_rational import implied_volatility_from_a_transformed_rational_guess
import time
def batch_enrich_parquets(source_dir, output_dir, file_pattern="*.parquet", enrichment_func=None):
    """
    批量处理文件夹中的所有parquet文件
    
    Args:
        source_dir: 源文件夹路径
        output_dir: 输出文件夹路径
        file_pattern: 文件匹配模式
        enrichment_func: 数据增强函数
    """
    import glob
    
    # 1. 获取所有parquet文件
    print(os.path.join(source_dir, file_pattern))
    source_files = glob.glob(os.path.join(source_dir, file_pattern))
    print(f"找到 {len(source_files)} 个parquet文件")
    
    # 2. 创建输出文件夹
    if not os.path.exists(output_dir):
        os.makedirs(output_dir)
        print(f"创建输出文件夹: {output_dir}")
    
    # 3. 处理每个文件
    results = []
    for source_path in source_files:
    
        print(f"\n处理文件: {source_path}")
        
        # 读取数据
        df = pd.read_parquet(source_path)

        df = df.copy()

        # 确保 datetime 列是 pandas Timestamp
        if "datetime" in df.columns:
            df["datetime"] = pd.to_datetime(df["datetime"])

        # 确保关键数值列类型正确
        numeric_cols = [
            "open", "high", "low", "close", "volume",
            "bid_px", "ask_px", "bid_sz", "ask_sz",
            "mid_px", "spread_px",
            "strike_price", "contract_multiplier",
        ]
        for col in numeric_cols:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce")

        # 确保 expiration 是 datetime
        if "expiration" in df.columns:
            df["expiration"] = pd.to_datetime(df["expiration"])

        


        
        # 执行数据增强
        if enrichment_func:
            df_enriched = enrichment_func(df)
        else:
            df_enriched = df
        
        # 生成输出路径
        filename = os.path.basename(source_path)
        output_path = os.path.join(output_dir, filename)
        
        # 保存
        df_enriched.to_parquet(output_path, index=False)
        
        #print(f"✓ 已保存: {output_path}")
        results.append({
            'source': source_path,
            'output': output_path,
            'rows': len(df_enriched),
            'columns': len(df_enriched.columns)
        })
            
        
    
    # 4. 输出汇总
    print(f"\n批量处理完成")
    print(f"成功: {len([r for r in results if 'error' not in r])}")
    print(f"失败: {len([r for r in results if 'error' in r])}")
    
    return results
def add_column(df):
    df_result=df.copy()
    df_result['iv_direct'] = np.nan
    df_result['iv_surface']=np.nan
    df_result['atm_vol']=np.nan
    df_result['price_surface']=np.nan
    df_result['delta']=np.nan
    df_result['gamma']=np.nan
    df_result['theta']=np.nan
    df_result['vega']=np.nan
    df_result['rho']=np.nan
    
    minute_of_chain=datetime(2025,1, 6, 11,30, 0)
    minute_of_chain_non_tz=minute_of_chain

    # 获取 df_opt 的时区信息
    df_tz = df["datetime"].dt.tz

    if df_tz is not None:
        # 数据有时区，给 minute_of_chain 也加上
        minute_of_chain = pd.Timestamp(minute_of_chain).tz_localize(df_tz)
        print(f"已添加时区: {df_tz}")
    else:
        # 数据无时区，保持无时区
        minute_of_chain = pd.Timestamp(minute_of_chain)
        print("数据无时区，保持无时区")


    minutes = sorted(df['datetime'].unique())
    print(f"共有 {len(minutes)} 个不同的分钟时刻")
    volsurface=[]
    for minute in minutes:
        
        rate_provider=RateProvider()
        rate=rate_provider.get_rate(as_of=minute)
        
        Optionchainextract=OptionChainExtractor()
        Optionchain=Optionchainextract.extract(df_options=df,as_of=minute)
        df_opt_minute=Optionchain.to_dataframe()
        if df_opt_minute.shape[0] ==0:
            continue
        
        df_opt_minute_call=df_opt_minute[df_opt_minute["option_type"]==1]
        df_opt_minute_put=df_opt_minute[df_opt_minute["option_type"]==-1]
        forward={}
        forwardcalcu=ForwardCalculator()

        for expiry in set(df_opt_minute["expiry"]):
            tau = (expiry - minute).days/365.25

            forward[expiry]=forwardcalcu.compute_forward_quick(calls=df_opt_minute_call,puts=df_opt_minute_put,tau=tau,rate=rate)

        
        try:
            fitting_svi=CalibrationPipeline(minute)
        
            df_opt_minute_iv=[]
            for _, row in df_opt_minute.iterrows():
                    df_opt_minute_iv.append({
                        "strike": row['strike'],
                        "price": row['mid'],  # 使用中间价
                        "expiry": row['expiry'],
                        "is_call": row['option_type'] == 1 # 或 1
                    })


            surface=fitting_svi.calibrate_surface(option_quotes=df_opt_minute_iv,forwards=forward,spot=rate)
        except Exception as e:
            print(f"⚠️ 跳过 {minute}: {e}")
            continue
        (strike_min, strike_max), (expiry_min, expiry_max) = surface.domain()

        # ============ 创建网格 ============
        n_strikes = 50
        n_expiries = 10

        strikes = np.linspace(strike_min, strike_max, n_strikes)

        # 创建到期日网格
        expiry_timestamps = np.linspace(
            expiry_min.timestamp(), 
            expiry_max.timestamp(), 
            n_expiries
        )
        expiries_dt = [datetime.fromtimestamp(t, tz=timezone.utc) for t in expiry_timestamps]
        surfacerepair=SVISurfaceRepairer()
        surface_repaired=surfacerepair.repair_surface(surface,strikes,expiries_dt)
        volsurface.append({
            "time":minute,
            "surface":surface,
            "surface_repaired":surface_repaired
        })
        
    instrin_count=0  
    for idx, row in df_result.iterrows():
        
        row_time = row['datetime']
        
        strike = row['strike_price']
        expiry=row["expiration"]
        
        surface_repaired1 = None
        for vol_data in volsurface:
            if vol_data['time'] == row_time:
                surface_repaired1 = vol_data['surface_repaired']
                break
        if surface_repaired1 is None:
            continue
        
        forward=surface_repaired1.forward_at(expiry=expiry)
        if row["instrument_class"]=="C":
            intrin= max(forward-strike,0)
        else:
            intrin=max(strike- forward, 0)
        tau = (expiry - row_time).days / 365.25
        if row["instrument_class"]=="P":
            is_call=-1.0
        else:
            is_call=1.0
        if row['close'] < intrin * (1):
            instrin_count+=1

            continue




        df_result.loc[idx, 'iv_direct']=implied_volatility_from_a_transformed_rational_guess(
                    price=row['close'],
                    F=forward,
                    K=strike,
                    T=tau,
                    q=is_call
                )
        try:
            df_result.loc[idx, 'iv_surface'] = surface_repaired1.vol(strike=strike,expiry=expiry)
            
            df_result.loc[idx, 'atm_vol']=surface_repaired1.atm_vol(forward=forward, expiry=expiry)
            
        
        
            if row["instrument_class"]=="C":
                put_call=OptionType.CALL
            else:
                put_call=OptionType.PUT





            pricing_request=VanillaOption(strike,expiry,put_call,"testing")
            market={"forward":forward,"rate":0.05}
            pricing_engine=Black76AnalyticEngine()
            price=pricing_engine.calculate(pricing_request,market,surface_repaired,row_time)
            
            df_result.loc[idx,'price_surface']=price.price
            df_result.loc[idx,'delta']=price.delta
            df_result.loc[idx,'gamma']=price.gamma
            df_result.loc[idx,'theta']=price.theta
            df_result.loc[idx,'vega']=price.vega
            df_result.loc[idx,'rho']=price.rho
            
        except Exception as e:
            
            continue
    print(df_result)
    print(instrin_count)  
    return df_result  
      









if __name__ == "__main__":  
# 使用示例
    begin_time=time.time()
    results = batch_enrich_parquets(
        source_dir="src/data/gc_options",
        output_dir="src/data/gc_options_modified",
        file_pattern="*.parquet",
        enrichment_func=add_column
    )
    end_time=time.time()
    
    timeused=end_time-begin_time
    print(f"程序运行时间: {timeused:.4f} 秒")

