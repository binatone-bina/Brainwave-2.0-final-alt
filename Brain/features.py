import numpy as np
import librosa

def extract_features(audio_array, sample_rate=22050):
    """
    Extracts features (RMS, ZCR, Pitch) from a numpy array.
    Matches the input expected by your 'voice.py' logic.
    """
    try:
        # 1. RMS (Volume/Energy)
        rms = np.mean(librosa.feature.rms(y=audio_array))
        
        # 2. Zero Crossing Rate (Roughness/Stability)
        zcr = np.mean(librosa.feature.zero_crossing_rate(y=audio_array))
        
        # 3. Pitch (Fundamental Frequency)
        # Using librosa's piptrack (faster than full pitch tracking for realtime)
        pitches, magnitudes = librosa.piptrack(y=audio_array, sr=sample_rate)
        # Get the pitch with the highest magnitude
        pitch_std = 0
        if np.any(magnitudes):
            indices = magnitudes > np.mean(magnitudes)
            pitch_std = np.std(pitches[indices])
        
        # Return the feature vector expected by the Model
        # [rms, zcr, pitch_std] -> This depends on how you trained it.
        # Assuming your PKL expects 3 features:
        return np.array([rms, zcr, pitch_std]).reshape(1, -1)
    
    except Exception as e:
        print(f"⚠️ Feature Extraction Error: {e}")
        # Return a safe dummy array of zeros if extraction fails
        return np.zeros((1, 3))